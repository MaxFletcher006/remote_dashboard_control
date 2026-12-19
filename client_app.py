"""
Lab PC Client
=============
Runs on each lab PC. After the user logs in it starts, connects to the dashboard server
over WSS, and carries out lock / sleep / shutdown commands from the admin.

  python client_pc_app.py                      run the app
  python client_pc_app.py --install-autostart  start automatically at login (Windows, Linux)
  python client_pc_app.py --remove-autostart
  python client_pc_app.py --dry-run            log actions instead of performing them (for testing)

Only dependency: pip install websockets   (Tkinter ships with Python)
"""
import argparse
import asyncio
import ctypes
import json
import logging
import math
import os
import platform
import queue
import random
import shlex
import shutil
import socket
import ssl
import subprocess
import sys
import threading
import time
import tkinter as tk
from logging.handlers import RotatingFileHandler
from pathlib import Path
from tkinter import font as tkfont
from tkinter import messagebox, ttk
from urllib.parse import urlparse

import websockets
from websockets.exceptions import ConnectionClosed

APP_NAME = "LabPCClient"
IS_WIN = sys.platform.startswith("win")
IS_MAC = sys.platform == "darwin"
SINGLE_INSTANCE_PORT = 47653
ACTIONS = ("lock", "sleep", "shutdown")
COLORS = {"ok": "#22a555", "warn": "#d4a017", "bad": "#c0392b"}
DRY_RUN = {"on": False}

log = logging.getLogger("labclient")


# ============================================================ config
def config_dir() -> Path:
    override = os.environ.get("LABCLIENT_CONFIG_DIR")
    if override:
        base = Path(override)
    elif IS_WIN:
        base = Path(os.environ.get("APPDATA", str(Path.home()))) / APP_NAME
    elif IS_MAC:
        base = Path.home() / "Library" / "Application Support" / APP_NAME
    else:
        base = Path(os.environ.get("XDG_CONFIG_HOME", str(Path.home() / ".config"))) / APP_NAME
    base.mkdir(parents=True, exist_ok=True)
    return base


CONFIG_FILE = config_dir() / "config.json"
DEFAULTS = {
    "server_url": "",          # wss://lab.example.com/ws/agent
    "pc_id": "",
    "token": "",
    "ca_file": "",             # only for a self-signed server certificate
    "warning_seconds": 30,     # countdown shown before sleep / shutdown
    "dry_run": False,
    "start_minimized": True,
}


def load_config() -> dict:
    cfg = dict(DEFAULTS)
    try:
        cfg.update(json.loads(CONFIG_FILE.read_text(encoding="utf-8")))
    except FileNotFoundError:
        pass
    except Exception:
        log.exception("Could not read %s", CONFIG_FILE)
    return cfg


def save_config(cfg: dict) -> None:
    tmp = CONFIG_FILE.with_suffix(".tmp")
    tmp.write_text(json.dumps(cfg, indent=2), encoding="utf-8")
    if not IS_WIN:
        os.chmod(tmp, 0o600)           # the token is a credential
    tmp.replace(CONFIG_FILE)


def normalize_url(raw: str) -> str:
    raw = raw.strip()
    if not raw:
        return ""
    if "://" not in raw:
        raw = "wss://" + raw
    u = urlparse(raw)
    scheme = {"https": "wss", "http": "ws"}.get(u.scheme, u.scheme)
    path = u.path if u.path not in ("", "/") else "/ws/agent"
    return f"{scheme}://{u.netloc}{path}"


def url_problem(url: str) -> str:
    if not url:
        return "Enter the server address."
    u = urlparse(url)
    if u.scheme == "wss" and u.hostname:
        return ""
    if u.scheme == "ws" and u.hostname in ("localhost", "127.0.0.1", "::1"):
        return ""                      # plain ws:// is accepted for local testing only
    return "Use a secure address (wss:// or https://)."


def config_problem(cfg: dict) -> str:
    if not (cfg["server_url"] and cfg["pc_id"] and cfg["token"]):
        return "Not set up yet. Open Settings."
    return url_problem(cfg["server_url"])


# ============================================================ system actions
def _run(cmd):
    kw = {"creationflags": 0x08000000} if IS_WIN else {}        # CREATE_NO_WINDOW
    r = subprocess.run(cmd, capture_output=True, text=True, timeout=30, **kw)
    if r.returncode != 0:
        raise RuntimeError(f"{cmd[0]} failed: {(r.stderr or r.stdout).strip()[:200]}")


def _first_working(cmds):
    last = None
    for cmd in cmds:
        if shutil.which(cmd[0]):
            try:
                return _run(cmd)
            except Exception as exc:
                last = exc
    raise last or RuntimeError("No supported command found on this system")


def system_action(action: str) -> None:
    if DRY_RUN["on"]:
        log.info("DRY RUN: would %s", action)
        return
    if action == "lock":
        if IS_WIN:
            if not ctypes.windll.user32.LockWorkStation():
                raise RuntimeError("LockWorkStation failed")
        elif IS_MAC:
            _run(["pmset", "displaysleepnow"])
        else:
            _first_working([["loginctl", "lock-session"], ["xdg-screensaver", "lock"],
                            ["gnome-screensaver-command", "-l"], ["dm-tool", "lock"]])
    elif action == "sleep":
        if IS_WIN:
            _run(["rundll32.exe", "powrprof.dll,SetSuspendState", "0,1,0"])
        elif IS_MAC:
            _run(["pmset", "sleepnow"])
        else:
            _first_working([["systemctl", "suspend"]])
    elif action == "shutdown":
        if IS_WIN:
            _run(["shutdown", "/s", "/f", "/t", "0"])
        elif IS_MAC:
            _run(["osascript", "-e", 'tell app "System Events" to shut down'])
        else:
            _first_working([["systemctl", "poweroff"], ["shutdown", "-h", "now"]])
    else:
        raise ValueError(action)


# ============================================================ network client (worker thread)
class AuthRejected(Exception):
    """Server refused us in a way retrying quickly will not fix."""


def close_code(exc):
    rcvd = getattr(exc, "rcvd", None)
    return rcvd.code if rcvd is not None else getattr(exc, "code", None)


def describe_error(exc) -> str:
    if isinstance(exc, ssl.SSLCertVerificationError):
        return "server certificate not trusted"
    if isinstance(exc, socket.gaierror):
        return "cannot resolve server address"
    if isinstance(exc, (asyncio.TimeoutError, TimeoutError)):
        return "server did not respond"
    if isinstance(exc, OSError):
        return "cannot reach server"
    return str(exc) or exc.__class__.__name__


def local_ip(url: str) -> str:
    try:
        host = urlparse(url).hostname or "8.8.8.8"
        with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as s:
            s.connect((host, 9))                 # UDP connect sends nothing; it just picks the interface
            return s.getsockname()[0]
    except Exception:
        return ""


class Client:
    def __init__(self):
        self.ui = queue.Queue()                  # worker -> UI messages
        self.loop = None
        self.wake = None
        self.session_task = None
        self.established = False

    def start(self):
        threading.Thread(target=self._thread, daemon=True, name="net").start()

    def reconnect_now(self):
        """Thread-safe: drop the current connection and reconnect with the saved settings."""
        if self.loop:
            self.loop.call_soon_threadsafe(self._kick)

    def _kick(self):
        self.wake.set()
        if self.session_task and not self.session_task.done():
            self.session_task.cancel()

    def status(self, text, level="warn"):
        log.info("status: %s", text)
        self.ui.put(("status", text, level))

    def _thread(self):
        self.loop = asyncio.new_event_loop()
        asyncio.set_event_loop(self.loop)
        self.wake = asyncio.Event()
        self.loop.run_until_complete(self.run_forever())

    async def _sleep(self, delay):
        try:
            await asyncio.wait_for(self.wake.wait(), delay)
        except asyncio.TimeoutError:
            pass
        self.wake.clear()

    async def run_forever(self):
        backoff = 2
        while True:
            cfg = load_config()
            problem = config_problem(cfg)
            if problem:
                self.status(problem, "bad")
                await self._sleep(None)
                continue
            self.established = False
            self.session_task = asyncio.ensure_future(self.session(cfg))
            try:
                await self.session_task
                delay = 2
            except asyncio.CancelledError:       # settings changed: reconnect straight away
                self.wake.clear()
                backoff = 2
                continue
            except AuthRejected as exc:
                self.status(str(exc), "bad")
                delay = 60
            except Exception as exc:
                log.warning("Connection lost: %r", exc)
                if self.established:
                    backoff = 2
                delay = backoff * random.uniform(0.8, 1.2)
                backoff = min(backoff * 2, 60)
                self.status(f"Disconnected: {describe_error(exc)}. Retrying in {int(delay)} s.", "warn")
            await self._sleep(delay)

    async def session(self, cfg):
        url = cfg["server_url"]
        self.status("Connecting…", "warn")
        ctx = ssl.create_default_context(cafile=cfg["ca_file"] or None) if url.startswith("wss://") else None
        async with websockets.connect(url, ssl=ctx, open_timeout=15, max_size=1 << 20) as ws:
            try:
                await ws.send(json.dumps({
                    "type": "hello", "pc_id": cfg["pc_id"], "token": cfg["token"],
                    "hostname": socket.gethostname(),
                    "os": f"{platform.system()} {platform.release()}",
                    "ip": local_ip(url),
                }))
                welcome = json.loads(await asyncio.wait_for(ws.recv(), 10))
                if welcome.get("type") != "welcome":
                    raise RuntimeError("Unexpected reply from server")
                interval = max(5, int(welcome.get("heartbeat_interval", 20)))
                self.established = True
                self.status("Connected to dashboard", "ok")

                hb = asyncio.ensure_future(self._heartbeat(ws, interval))
                try:
                    while True:
                        await self._handle(ws, json.loads(await ws.recv()))
                finally:
                    hb.cancel()
            except ConnectionClosed as exc:
                code = close_code(exc)
                if code == 4401:
                    raise AuthRejected("Server rejected this PC ID or token. Open Settings.")
                if code == 4001:
                    raise AuthRejected("This PC was removed from the dashboard.")
                if code == 4000:
                    raise AuthRejected("Another client is using the same PC ID.")
                raise

    async def _heartbeat(self, ws, interval):
        try:
            while True:
                await asyncio.sleep(interval)
                await ws.send('{"type":"heartbeat"}')
        except Exception:
            pass                                  # the receive loop reports the broken connection

    async def _handle(self, ws, msg):
        if msg.get("type") != "command":
            return                                # heartbeat_ack and anything unknown
        cmd_id, action = msg.get("id"), msg.get("action")
        log.info("command %s: %s", cmd_id, action)

        async def ack(ok, error=""):
            await ws.send(json.dumps({"type": "ack", "id": cmd_id, "ok": ok, "error": error}))

        if action not in ACTIONS:
            return await ack(False, f"Unsupported action: {action}")
        self.ui.put(("last_command", action))

        if action == "lock":
            # Locking does not drop the connection, so run it first and report the real result.
            try:
                await asyncio.get_running_loop().run_in_executor(None, system_action, "lock")
            except Exception as exc:
                log.exception("lock failed")
                return await ack(False, str(exc)[:200])
            return await ack(True)

        # Sleep / shutdown: acknowledge BEFORE acting (the connection dies with the PC),
        # then the UI shows the warning countdown and performs the action when it ends.
        await ack(True)
        self.ui.put(("warn", action))


# ============================================================ UI (main thread)
class App:
    TEXT = {
        "shutdown": ("This computer will shut down",
                     "The lab administrator has requested a shutdown. Save your work now."),
        "sleep": ("This computer will go to sleep",
                  "The lab administrator has requested sleep mode. Save your work now."),
    }

    def __init__(self, root: tk.Tk, client: Client):
        self.root, self.client = root, client
        self.pending = None
        self.tick_job = None
        self.warn = None
        self.dlg = None
        self.fonts = {
            "title": self._font(15, True), "big": self._font(44, True), "h": self._font(18, True),
        }

        root.title("Lab PC Client")
        root.geometry("380x250")
        root.resizable(False, False)
        root.protocol("WM_DELETE_WINDOW", root.iconify)      # closing only minimizes

        body = ttk.Frame(root, padding=16)
        body.pack(fill="both", expand=True)
        ttk.Label(body, text="Lab PC Client", font=self.fonts["title"]).pack(anchor="w")

        row = ttk.Frame(body)
        row.pack(fill="x", pady=(10, 2))
        self.dot = tk.Label(row, text="●", fg=COLORS["warn"])
        self.dot.pack(side="left")
        self.status_var = tk.StringVar(value="Starting…")
        ttk.Label(row, textvariable=self.status_var, wraplength=310, justify="left").pack(side="left", padx=6)

        self.info_var = tk.StringVar()
        ttk.Label(body, textvariable=self.info_var, justify="left").pack(anchor="w", pady=(8, 0))
        self.last_var = tk.StringVar(value="Last command: none")
        ttk.Label(body, textvariable=self.last_var).pack(anchor="w", pady=(4, 0))

        btns = ttk.Frame(body)
        btns.pack(side="bottom", anchor="e")
        ttk.Button(btns, text="Settings", command=self.open_settings).pack(side="left", padx=4)
        ttk.Button(btns, text="Minimize", command=root.iconify).pack(side="left")

        self.refresh_info()
        self.poll()

    def _font(self, size, bold=False):
        f = tkfont.nametofont("TkDefaultFont").copy()
        f.configure(size=size, weight="bold" if bold else "normal")
        return f

    def refresh_info(self):
        cfg = load_config()
        host = urlparse(cfg["server_url"]).netloc or "not set"
        self.info_var.set(f"Server: {host}\nPC ID: {cfg['pc_id'] or 'not set'}")

    # ---- messages from the network thread
    def poll(self):
        try:
            while True:
                kind, *args = self.client.ui.get_nowait()
                if kind == "status":
                    self.status_var.set(args[0])
                    self.dot.configure(fg=COLORS[args[1]])
                elif kind == "last_command":
                    self.last_var.set(f"Last command: {args[0]} at {time.strftime('%H:%M:%S')}")
                elif kind == "warn":
                    self.start_warning(args[0])
                elif kind == "action_failed":
                    self.close_warning()
                    self.status_var.set(f"Could not {args[0]}: {args[1]}")
                    self.dot.configure(fg=COLORS["bad"])
                elif kind == "action_done" and args[0] == "sleep":
                    self.root.after(3000, self.close_warning)
        except queue.Empty:
            pass
        self.root.after(150, self.poll)

    # ---- warning countdown
    def start_warning(self, action):
        rank = {"sleep": 1, "shutdown": 2}
        if self.pending and rank[self.pending["action"]] >= rank[action]:
            return                                   # same or stronger action already counting down
        try:
            secs = int(load_config()["warning_seconds"])
        except (TypeError, ValueError):
            secs = 30
        secs = min(max(secs, 5), 300)
        if self.tick_job:
            self.root.after_cancel(self.tick_job)
        self.pending = {"action": action, "ends": time.monotonic() + secs, "total": secs}
        self.show_warning(action, secs)
        self.tick()

    def show_warning(self, action, secs):
        if self.warn is None or not self.warn["win"].winfo_exists():
            w = tk.Toplevel(self.root)
            w.title("Lab PC Client")
            w.protocol("WM_DELETE_WINDOW", lambda: None)      # cannot be dismissed
            w.resizable(False, False)
            w.configure(bg="#ffffff")
            head = tk.Label(w, bg="#b3261e", fg="#ffffff", font=self.fonts["h"], pady=14, padx=24)
            head.pack(fill="x")
            msg = tk.Label(w, bg="#ffffff", fg="#17212b", wraplength=440, pady=12, padx=24)
            msg.pack()
            count = tk.Label(w, bg="#ffffff", fg="#b3261e", font=self.fonts["big"])
            count.pack()
            tk.Label(w, text="seconds", bg="#ffffff", fg="#5d6b78").pack()
            bar = ttk.Progressbar(w, length=440, mode="determinate")
            bar.pack(padx=24, pady=(10, 12))
            cancel = ttk.Button(w, text="Cancel", command=self.cancel_warning)
            cancel.pack(pady=(0, 20), ipadx=18, ipady=4)
            w.bind("<Escape>", lambda _e: self.cancel_warning())
            self.warn = {"win": w, "head": head, "msg": msg, "count": count, "bar": bar, "cancel": cancel}
        self.warn["cancel"].configure(state="normal")       # re-enable when escalating sleep -> shutdown
        title, text = self.TEXT[action]
        self.warn["head"].configure(text=title)
        self.warn["msg"].configure(text=text)
        self.warn["bar"].configure(maximum=secs, value=secs)
        self.warn["count"].configure(text=str(secs))
        w = self.warn["win"]
        w.update_idletasks()
        x = (w.winfo_screenwidth() - w.winfo_reqwidth()) // 2
        y = (w.winfo_screenheight() - w.winfo_reqheight()) // 3
        w.geometry(f"+{x}+{y}")
        self.keep_on_top()

    def keep_on_top(self):
        w = self.warn["win"]
        w.attributes("-topmost", True)
        w.lift()
        try:
            w.focus_force()
        except tk.TclError:
            pass

    def tick(self):
        p = self.pending
        if not p:
            return
        left = math.ceil(p["ends"] - time.monotonic())
        if left <= 0:
            return self.finish()
        self.warn["count"].configure(text=str(left))
        self.warn["bar"].configure(value=left)
        self.keep_on_top()
        self.tick_job = self.root.after(250, self.tick)

    def finish(self):
        action = self.pending["action"]
        self.pending = None
        self.warn["count"].configure(text="0")
        self.warn["cancel"].configure(state="disabled")      # too late to cancel
        self.warn["msg"].configure(text="Shutting down now…" if action == "shutdown" else "Going to sleep now…")

        def work():
            try:
                system_action(action)
                self.client.ui.put(("action_done", action))
            except Exception as exc:
                log.exception("%s failed", action)
                self.client.ui.put(("action_failed", action, str(exc)[:150]))
        threading.Thread(target=work, daemon=True).start()

    def cancel_warning(self):
        p = self.pending
        if not p:                                    # already executing, nothing to cancel
            return
        if self.tick_job:
            self.root.after_cancel(self.tick_job)
            self.tick_job = None
        self.pending = None
        self.close_warning()
        log.info("%s cancelled by user", p["action"])
        self.last_var.set(f"Last command: {p['action']} cancelled at {time.strftime('%H:%M:%S')}")

    def close_warning(self):
        if self.warn and self.warn["win"].winfo_exists():
            self.warn["win"].destroy()
        self.warn = None

    # ---- settings
    def open_settings(self):
        if self.dlg is not None and self.dlg.winfo_exists():
            self.dlg.lift()
            return
        cfg = load_config()
        d = self.dlg = tk.Toplevel(self.root)
        d.title("Settings")
        d.transient(self.root)
        d.resizable(False, False)
        body = ttk.Frame(d, padding=16)
        body.pack()
        rows = [("Server address (for example lab.example.com)", "server_url", False),
                ("PC ID", "pc_id", False),
                ("Token", "token", True),
                ("Certificate file (only for a self-signed server)", "ca_file", False)]
        vars_ = {}
        for i, (label, key, secret) in enumerate(rows):
            ttk.Label(body, text=label).grid(row=i * 2, column=0, sticky="w", pady=(10 if i else 0, 0))
            vars_[key] = tk.StringVar(value=cfg[key])
            ttk.Entry(body, textvariable=vars_[key], width=48, show="•" if secret else "").grid(
                row=i * 2 + 1, column=0, sticky="we")
        err = tk.StringVar()
        ttk.Label(body, textvariable=err, foreground="#a32018", wraplength=360).grid(row=8, column=0, sticky="w", pady=(8, 0))

        def save():
            url = normalize_url(vars_["server_url"].get())
            problem = url_problem(url)
            pc_id, token, ca = (vars_[k].get().strip() for k in ("pc_id", "token", "ca_file"))
            if problem:
                return err.set(problem)
            if not pc_id or not token:
                return err.set("PC ID and token are required.")
            if ca and not Path(ca).is_file():
                return err.set("Certificate file not found.")
            cfg.update(server_url=url, pc_id=pc_id, token=token, ca_file=ca)
            save_config(cfg)
            d.destroy()
            self.refresh_info()
            self.client.reconnect_now()

        btns = ttk.Frame(body)
        btns.grid(row=9, column=0, sticky="e", pady=(14, 0))
        ttk.Button(btns, text="Cancel", command=d.destroy).pack(side="left", padx=4)
        ttk.Button(btns, text="Save", command=save).pack(side="left")
        d.grab_set()


# ============================================================ autostart
def launch_command():
    if getattr(sys, "frozen", False):                 # PyInstaller build
        return [sys.executable]
    exe = sys.executable
    if IS_WIN:
        pyw = Path(exe).with_name("pythonw.exe")      # no console window
        if pyw.exists():
            exe = str(pyw)
    return [exe, str(Path(__file__).resolve())]


def autostart_file() -> Path:
    return Path.home() / ".config" / "autostart" / "lab-pc-client.desktop"


def install_autostart():
    cmd = launch_command()
    if IS_WIN:
        import winreg
        with winreg.CreateKey(winreg.HKEY_CURRENT_USER, r"Software\Microsoft\Windows\CurrentVersion\Run") as k:
            winreg.SetValueEx(k, APP_NAME, 0, winreg.REG_SZ, subprocess.list2cmdline(cmd))
    elif IS_MAC:
        raise SystemExit("Autostart is not implemented for macOS.")
    else:
        f = autostart_file()
        f.parent.mkdir(parents=True, exist_ok=True)
        f.write_text("[Desktop Entry]\nType=Application\nName=Lab PC Client\n"
                     f"Exec={shlex.join(cmd)}\nX-GNOME-Autostart-enabled=true\n")
    print("Autostart enabled. The app will start the next time this user logs in.")


def remove_autostart():
    if IS_WIN:
        import winreg
        try:
            with winreg.OpenKey(winreg.HKEY_CURRENT_USER, r"Software\Microsoft\Windows\CurrentVersion\Run",
                                0, winreg.KEY_SET_VALUE) as k:
                winreg.DeleteValue(k, APP_NAME)
        except FileNotFoundError:
            pass
    else:
        autostart_file().unlink(missing_ok=True)
    print("Autostart removed.")


# ============================================================ main
def setup_logging():
    handlers = [RotatingFileHandler(config_dir() / "client.log", maxBytes=200_000, backupCount=2, encoding="utf-8")]
    if sys.stderr:
        handlers.append(logging.StreamHandler())
    logging.basicConfig(level=logging.INFO, handlers=handlers,
                        format="%(asctime)s %(levelname)s %(message)s")


def main():
    ap = argparse.ArgumentParser(description="Lab PC Client")
    ap.add_argument("--install-autostart", action="store_true")
    ap.add_argument("--remove-autostart", action="store_true")
    ap.add_argument("--dry-run", action="store_true", help="log actions instead of performing them")
    args = ap.parse_args()

    if args.install_autostart:
        return install_autostart()
    if args.remove_autostart:
        return remove_autostart()

    setup_logging()
    DRY_RUN["on"] = args.dry_run or bool(load_config()["dry_run"])

    # One instance only. Two clients with the same PC ID would keep kicking each other off.
    lock = socket.socket()
    try:
        lock.bind(("127.0.0.1", SINGLE_INSTANCE_PORT))
        lock.listen(1)
    except OSError:
        r = tk.Tk()
        r.withdraw()
        messagebox.showinfo("Lab PC Client", "Lab PC Client is already running.")
        return

    root = tk.Tk()
    client = Client()
    app = App(root, client)
    client.start()
    cfg = load_config()
    if config_problem(cfg) and not cfg["server_url"]:
        root.after(400, app.open_settings)                # first run
    elif cfg["start_minimized"]:
        root.after(100, root.iconify)
    log.info("Started (dry_run=%s)", DRY_RUN["on"])
    root.mainloop()


if __name__ == "__main__":
    main()
