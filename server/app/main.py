import asyncio
import hmac
import logging
import time
from contextlib import asynccontextmanager
from pathlib import Path
from typing import Literal

from fastapi import Depends, FastAPI, HTTPException, Request, WebSocket, WebSocketDisconnect
from fastapi.security import HTTPAuthorizationCredentials, HTTPBearer
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel, Field

from . import db
from .config import settings
from .manager import manager
from .security import create_token, decode_token, hash_token, new_agent_token, verify_password

log = logging.getLogger("labdash")
logging.basicConfig(level=logging.INFO)

FRONTEND_DIR = Path(__file__).resolve().parents[2] / "frontend"
Action = Literal["lock", "sleep", "shutdown"]


async def watchdog() -> None:
    while True:
        await asyncio.sleep(15)
        await manager.drop_stale(settings.heartbeat_timeout)


@asynccontextmanager
async def lifespan(app: FastAPI):
    db.init()
    task = asyncio.create_task(watchdog())
    yield
    task.cancel()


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
        await ws.send_json({"type": "snapshot", "pcs": manager.snapshot(), "logs": db.recent_logs(50)})
        while True:
            await ws.receive_text()      # nothing expected; keeps the socket open
    except (WebSocketDisconnect, asyncio.TimeoutError):
        pass
    except Exception:
        log.exception("Admin socket error")
    finally:
        manager.admins.discard(ws)


# ------------------------------------------------------------------ frontend (must be last)
app.mount("/", StaticFiles(directory=FRONTEND_DIR, html=True), name="frontend")
