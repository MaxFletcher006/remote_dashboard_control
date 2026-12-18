import asyncio
import logging
import time
import uuid
from dataclasses import dataclass, field

from fastapi import WebSocket

from . import db

log = logging.getLogger("labdash.manager")


@dataclass
class AgentConn:
    ws: WebSocket
    hostname: str = ""
    os: str = ""
    ip: str = ""
    last_seen: float = field(default_factory=time.time)


class Manager:
    def __init__(self) -> None:
        self.agents: dict[str, AgentConn] = {}
        self.admins: set[WebSocket] = set()
        self.pending: dict[str, tuple[str, asyncio.Future]] = {}   # cmd_id -> (pc_id, future)

    # ---------- serialisation ----------
    def serialize(self, pc: dict) -> dict:
        agent = self.agents.get(pc["id"])
        return {
            "id": pc["id"],
            "name": pc["name"],
            "hostname": agent.hostname if agent else pc["hostname"],
            "os": agent.os if agent else pc["os"],
            "ip": agent.ip if agent else pc["ip"],
            "online": agent is not None,
            "last_seen": agent.last_seen if agent else pc["last_seen"],
        }

    def snapshot(self) -> list[dict]:
        return [self.serialize(pc) for pc in db.list_pcs()]

    # ---------- admins ----------
    async def broadcast(self, message: dict) -> None:
        for ws in list(self.admins):
            try:
                await ws.send_json(message)
            except Exception:
                self.admins.discard(ws)

    async def broadcast_pc(self, pc_id: str) -> None:
        pc = db.get_pc(pc_id)
        if pc:
            await self.broadcast({"type": "pc_update", "pc": self.serialize(pc)})

    # ---------- agents ----------
    async def register_agent(self, pc_id: str, ws: WebSocket, hostname: str, os_name: str, ip: str) -> None:
        old = self.agents.get(pc_id)
        if old:
            try:
                await old.ws.close(code=4000)   # replaced by a newer connection
            except Exception:
                pass
        self.agents[pc_id] = AgentConn(ws=ws, hostname=hostname, os=os_name, ip=ip)
        db.update_pc_info(pc_id, hostname, os_name, ip)
        await self.broadcast_pc(pc_id)

    async def unregister_agent(self, pc_id: str, ws: WebSocket) -> None:
        agent = self.agents.get(pc_id)
        if not agent or agent.ws is not ws:      # already replaced by a newer connection
            return
        del self.agents[pc_id]
        db.set_last_seen(pc_id, agent.last_seen)
        for cmd_id, (owner, fut) in list(self.pending.items()):
            if owner == pc_id and not fut.done():
                fut.set_result({"disconnected": True})
        await self.broadcast_pc(pc_id)

    async def kick(self, pc_id: str) -> None:
        agent = self.agents.get(pc_id)
        if agent:
            try:
                await agent.ws.close(code=4001)
            except Exception:
                pass

    def touch(self, pc_id: str) -> None:
        agent = self.agents.get(pc_id)
        if agent:
            agent.last_seen = time.time()

    async def drop_stale(self, timeout: float) -> None:
        now = time.time()
        for pc_id, agent in list(self.agents.items()):
            if now - agent.last_seen > timeout:
                log.warning("Dropping %s: no heartbeat for %ss", pc_id, int(now - agent.last_seen))
                try:
                    await agent.ws.close(code=4408)
                except Exception:
                    pass

    # ---------- commands ----------
    def resolve_ack(self, pc_id: str, msg: dict) -> None:
        entry = self.pending.get(str(msg.get("id")))
        if entry and entry[0] == pc_id and not entry[1].done():
            entry[1].set_result(msg)

    async def send_command(self, pc_id: str, action: str, timeout: float) -> dict:
        agent = self.agents.get(pc_id)
        if not agent:
            return {"status": "offline", "detail": "PC is offline"}

        cmd_id = uuid.uuid4().hex
        fut: asyncio.Future = asyncio.get_running_loop().create_future()
        self.pending[cmd_id] = (pc_id, fut)
        try:
            await agent.ws.send_json({"type": "command", "id": cmd_id, "action": action})
            res = await asyncio.wait_for(fut, timeout)
            if res.get("disconnected"):
                return {"status": "disconnected",
                        "detail": "PC disconnected before acknowledging (it may be shutting down)"}
            if res.get("ok"):
                return {"status": "ok", "detail": ""}
            return {"status": "failed", "detail": str(res.get("error") or "Command failed")[:300]}
        except asyncio.TimeoutError:
            return {"status": "timeout", "detail": f"No acknowledgement within {timeout:g}s"}
        except Exception as exc:
            return {"status": "error", "detail": str(exc)[:300]}
        finally:
            self.pending.pop(cmd_id, None)


manager = Manager()
