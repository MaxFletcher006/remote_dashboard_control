import asyncio
import hmac
import json
import logging
import sqlite3
import time
from contextlib import asynccontextmanager
from pathlib import Path
from typing import Literal

from fastapi import Depends, FastAPI, HTTPException, Request, WebSocket, WebSocketDisconnect
from fastapi.security import HTTPAuthorizationCredentials, HTTPBearer
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel, Field

from . import db, occupancy
from .config import settings
from .manager import manager
from .security import create_token, decode_token, hash_token, new_agent_token, verify_password

log = logging.getLogger("labdash")
logging.basicConfig(level=logging.INFO)

FRONTEND_DIR = Path(__file__).resolve().parents[2] / "frontend"
Action = Literal["lock", "sleep", "shutdown"]

# Doorway occupancy (shadow mode: display only, never triggers a command)
store = occupancy.StateStore(settings.occupancy_ttl, settings.vacancy_seconds, settings.wall_age)
sensors: dict[str, WebSocket] = {}      # room_id -> connected sensor socket


async def watchdog() -> None:
    while True:
        await asyncio.sleep(15)
        await manager.drop_stale(settings.heartbeat_timeout)


@asynccontextmanager
async def lifespan(app: FastAPI):
    db.init()
    tasks = [asyncio.create_task(watchdog()), asyncio.create_task(rooms_loop())]
    yield
    for t in tasks:
        t.cancel()


app = FastAPI(title="Lab PC Control", lifespan=lifespan, docs_url=None, redoc_url=None)

# ------------------------------------------------------------------ auth
bearer = HTTPBearer(auto_error=False)


def current_admin(creds: HTTPAuthorizationCredentials | None = Depends(bearer)) -> str:
    sub = decode_token(creds.credentials, settings.jwt_secret) if creds else None
    if not sub:
        raise HTTPException(401, "Not authenticated")
    return sub


_login_fails: dict[str, list[float]] = {}


def _check_rate_limit(ip: str) -> None:
    now = time.time()
    recent = [t for t in _login_fails.get(ip, []) if now - t < 300]
    _login_fails[ip] = recent
    if len(recent) >= 5:
        raise HTTPException(429, "Too many failed attempts. Try again in a few minutes.")


class LoginIn(BaseModel):
    username: str = Field(max_length=100)
    password: str = Field(max_length=200)


@app.post("/api/login")
async def login(body: LoginIn, request: Request):
    ip = request.client.host if request.client else "unknown"
    _check_rate_limit(ip)
    user_ok = hmac.compare_digest(body.username, settings.admin_username)
    pass_ok = verify_password(body.password, settings.admin_password_hash)   # always run: constant work
    if not (user_ok and pass_ok):
        _login_fails.setdefault(ip, []).append(time.time())
        raise HTTPException(401, "Wrong username or password")
    _login_fails.pop(ip, None)
    return {"token": create_token(body.username, settings.jwt_secret, settings.jwt_ttl_minutes)}


# ------------------------------------------------------------------ PCs
class PCCreate(BaseModel):
    name: str = Field(min_length=1, max_length=64)


@app.get("/api/pcs")
async def list_pcs(_: str = Depends(current_admin)):
    return manager.snapshot()


@app.post("/api/pcs", status_code=201)
async def create_pc(body: PCCreate, _: str = Depends(current_admin)):
    token = new_agent_token()
    pc = db.create_pc(body.name.strip(), hash_token(token))
    await manager.broadcast_pc(pc["id"])
    # The token is shown once. Only its hash is stored.
    return {"pc": manager.serialize(pc), "pc_id": pc["id"], "token": token}


@app.delete("/api/pcs/{pc_id}")
async def delete_pc(pc_id: str, _: str = Depends(current_admin)):
    await manager.kick(pc_id)
    if not db.delete_pc(pc_id):
        raise HTTPException(404, "PC not found")
    await manager.broadcast({"type": "pc_removed", "id": pc_id})
    return {"ok": True}


# ------------------------------------------------------------------ commands
class BulkCommand(BaseModel):
    pc_ids: list[str] = Field(min_length=1, max_length=200)
    action: Action


async def _run(pc_id: str, action: str, admin: str) -> dict:
    pc = db.get_pc(pc_id)
    if not pc:
        return {"pc_id": pc_id, "status": "unknown", "detail": "PC not found"}
    result = await manager.send_command(pc_id, action, settings.command_timeout)
    entry = db.add_log(pc_id, pc["name"], action, result["status"], result["detail"], admin)
    await manager.broadcast({"type": "log", "entry": entry})
    return {"pc_id": pc_id, "name": pc["name"], **result}


@app.post("/api/commands")
async def run_commands(body: BulkCommand, admin: str = Depends(current_admin)):
    ids = list(dict.fromkeys(body.pc_ids))
    results = await asyncio.gather(*(_run(i, body.action, admin) for i in ids))
    return {"action": body.action, "results": results}


@app.get("/api/logs")
async def logs(limit: int = 100, _: str = Depends(current_admin)):
    return db.recent_logs(min(max(limit, 1), 500))


# ------------------------------------------------------------------ websockets
@app.websocket("/ws/agent")
async def agent_ws(ws: WebSocket):
    """PC client endpoint. Protocol is documented in the README."""
    await ws.accept()
    pc_id: str | None = None
    try:
        hello = await asyncio.wait_for(ws.receive_json(), timeout=10)
        pc = db.get_pc(str(hello.get("pc_id", "")))
        token_ok = bool(pc) and hmac.compare_digest(pc["token_hash"], hash_token(str(hello.get("token", ""))))
        if hello.get("type") != "hello" or not token_ok:
            await ws.close(code=4401)
            return
        pc_id = pc["id"]
        await manager.register_agent(
            pc_id, ws,
            hostname=str(hello.get("hostname", ""))[:100],
            os_name=str(hello.get("os", ""))[:100],
            ip=str(hello.get("ip", ""))[:64],
        )
        await ws.send_json({"type": "welcome", "heartbeat_interval": settings.heartbeat_interval})
        log.info("Agent connected: %s (%s)", pc["name"], pc_id)

        while True:
            msg = await ws.receive_json()
            kind = msg.get("type")
            if kind == "heartbeat":
                manager.touch(pc_id)
                await ws.send_json({"type": "heartbeat_ack"})
            elif kind == "ack":
                manager.touch(pc_id)
                manager.resolve_ack(pc_id, msg)
    except (WebSocketDisconnect, asyncio.TimeoutError):
        pass
    except Exception:
        log.exception("Agent socket error (%s)", pc_id)
    finally:
        if pc_id:
            await manager.unregister_agent(pc_id, ws)
            log.info("Agent disconnected: %s", pc_id)


@app.websocket("/ws/admin")
async def admin_ws(ws: WebSocket):
    await ws.accept()
    try:
        msg = await asyncio.wait_for(ws.receive_json(), timeout=10)
        sub = decode_token(str(msg.get("token", "")), settings.jwt_secret) if msg.get("type") == "auth" else None
        if not sub:
            await ws.close(code=4401)
            return
        manager.admins.add(ws)
        await ws.send_json({"type": "snapshot", "pcs": manager.snapshot(), "logs": db.recent_logs(50),
                            "rooms": rooms_snapshot()})
        while True:
            await ws.receive_text()      # nothing expected; keeps the socket open
    except (WebSocketDisconnect, asyncio.TimeoutError):
        pass
    except Exception:
        log.exception("Admin socket error")
    finally:
        manager.admins.discard(ws)


# ------------------------------------------------------------------ rooms (doorway occupancy)
def rooms_snapshot() -> list[dict]:
    views = store.view(time.monotonic())
    out = []
    for row in db.list_rooms():
        rid = row["id"]
        connected = rid in sensors
        v = views.get(rid) or {
            "state": "UNKNOWN", "occupied": None, "people_count": None, "entries": 0, "exits": 0,
            "camera_fresh": False, "reason": "waiting_for_data" if connected else "sensor_offline",
            "server_zero_seconds": 0, "last_message_age_s": None, "vacancy_delay": settings.vacancy_seconds,
        }
        out.append({
            "room_id": rid, "name": row["name"] or rid, "connected": connected,
            "mode": "SHADOW", "allow_shutdown": False,
            **{k: v.get(k) for k in ("state", "occupied", "people_count", "entries", "exits", "camera_fresh",
                                     "reason", "last_message_age_s", "vacancy_delay")},
            "server_zero_seconds": v.get("server_zero_seconds", 0),
        })
    return out


async def broadcast_rooms() -> None:
    if manager.admins:
        await manager.broadcast({"type": "rooms", "rooms": rooms_snapshot()})


async def rooms_loop() -> None:
    while True:                      # state also changes with time alone, so push it regularly
        await asyncio.sleep(2)
        try:
            await broadcast_rooms()
        except Exception:
            log.exception("rooms broadcast failed")


class RoomCreate(BaseModel):
    room_id: str = Field(pattern=r"^[A-Za-z0-9_-]{1,64}$")
    name: str = Field(default="", max_length=64)


@app.get("/api/rooms")
async def list_rooms(_: str = Depends(current_admin)):
    return rooms_snapshot()


@app.post("/api/rooms", status_code=201)
async def create_room(body: RoomCreate, _: str = Depends(current_admin)):
    token = new_agent_token()
    try:
        db.create_room(body.room_id, body.name.strip(), hash_token(token))
    except sqlite3.IntegrityError:
        raise HTTPException(409, "A room with this ID already exists")
    await broadcast_rooms()
    room = next(r for r in rooms_snapshot() if r["room_id"] == body.room_id)
    return {"room": room, "room_id": body.room_id, "token": token}      # token is shown once


@app.delete("/api/rooms/{room_id}")
async def delete_room(room_id: str, _: str = Depends(current_admin)):
    ws = sensors.pop(room_id, None)
    if ws:
        try:
            await ws.close(code=4001)
        except Exception:
            pass
    if not db.delete_room(room_id):
        raise HTTPException(404, "Room not found")
    store.forget(room_id)
    await broadcast_rooms()
    return {"ok": True}


@app.websocket("/ws/sensor")
async def sensor_ws(ws: WebSocket):
    """Doorway counter (Raspberry Pi). Protocol is documented in the README."""
    await ws.accept()
    room_id = boot_id = None
    try:
        raw = await asyncio.wait_for(ws.receive_text(), timeout=10)
        hello = json.loads(raw) if len(raw) <= 2048 else {}
        room = db.get_room(str(hello.get("room_id", "")))
        token_ok = bool(room) and hmac.compare_digest(room["token_hash"], hash_token(str(hello.get("token", ""))))
        if hello.get("type") != "hello" or not token_ok or not occupancy.valid_room(hello.get("boot_id")):
            await ws.close(code=4401)
            return
        room_id, boot_id = room["id"], hello["boot_id"]
        old = sensors.get(room_id)
        sensors[room_id] = ws
        if old:                                    # a restarted Pi replaces its stale connection
            try:
                await old.close(code=4000)
            except Exception:
                pass
        await ws.send_json({"type": "welcome", "ttl": settings.occupancy_ttl})
        log.info("Sensor connected: %s", room_id)
        await broadcast_rooms()

        while True:
            raw = await ws.receive_text()
            if len(raw) > 8192:
                continue
            msg = json.loads(raw)
            kind = msg.get("type")
            if kind == "occupancy":
                p = msg.get("payload")
                if isinstance(p, dict) and p.get("boot_id") != boot_id:
                    ok, detail = False, "boot id differs from hello"
                else:
                    ok, detail = store.ingest(room_id, "occupancy", p, time.monotonic(), time.time())
                if not ok:
                    log.warning("Rejected %s: %s", room_id, detail)
                await ws.send_json({"type": "ack", "seq": p.get("seq") if isinstance(p, dict) else None,
                                    "ok": ok, "detail": detail})
            elif kind == "offline":
                store.mark_offline(room_id, boot_id)
    except (WebSocketDisconnect, asyncio.TimeoutError, ValueError):
        pass
    except Exception:
        log.exception("Sensor socket error (%s)", room_id)
    finally:
        if room_id and sensors.get(room_id) is ws:
            del sensors[room_id]
            store.mark_offline(room_id, boot_id)          # connection lost => UNKNOWN, never "empty"
            log.info("Sensor disconnected: %s", room_id)
            try:
                await broadcast_rooms()
            except Exception:
                pass


# ------------------------------------------------------------------ frontend (must be last)
app.mount("/", StaticFiles(directory=FRONTEND_DIR, html=True), name="frontend")
