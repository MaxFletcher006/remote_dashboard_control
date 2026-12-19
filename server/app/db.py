import secrets
import sqlite3
import time

from .config import settings

_conn = sqlite3.connect(settings.db_path, check_same_thread=False)
_conn.row_factory = sqlite3.Row


def init() -> None:
    _conn.executescript(
        """
        PRAGMA journal_mode=WAL;
        CREATE TABLE IF NOT EXISTS pcs (
            id         TEXT PRIMARY KEY,
            name       TEXT NOT NULL,
            token_hash TEXT NOT NULL,
            hostname   TEXT DEFAULT '',
            os         TEXT DEFAULT '',
            ip         TEXT DEFAULT '',
            last_seen  REAL,
            created_at REAL NOT NULL
        );
        CREATE TABLE IF NOT EXISTS rooms (
            id         TEXT PRIMARY KEY,
            name       TEXT NOT NULL,
            token_hash TEXT NOT NULL,
            created_at REAL NOT NULL
        );
        CREATE TABLE IF NOT EXISTS command_log (
            id      INTEGER PRIMARY KEY AUTOINCREMENT,
            ts      REAL NOT NULL,
            pc_id   TEXT NOT NULL,
            pc_name TEXT NOT NULL,
            action  TEXT NOT NULL,
            status  TEXT NOT NULL,
            detail  TEXT DEFAULT '',
            admin   TEXT NOT NULL
        );
        """
    )
    _conn.commit()


def list_pcs() -> list[dict]:
    return [dict(r) for r in _conn.execute("SELECT * FROM pcs ORDER BY name COLLATE NOCASE")]


def get_pc(pc_id: str) -> dict | None:
    row = _conn.execute("SELECT * FROM pcs WHERE id = ?", (pc_id,)).fetchone()
    return dict(row) if row else None


def create_pc(name: str, token_hash: str) -> dict:
    pc_id = "pc-" + secrets.token_hex(4)
    _conn.execute(
        "INSERT INTO pcs (id, name, token_hash, created_at) VALUES (?, ?, ?, ?)",
        (pc_id, name, token_hash, time.time()),
    )
    _conn.commit()
    return get_pc(pc_id)


def delete_pc(pc_id: str) -> bool:
    cur = _conn.execute("DELETE FROM pcs WHERE id = ?", (pc_id,))
    _conn.commit()
    return cur.rowcount > 0


def update_pc_info(pc_id: str, hostname: str, os_name: str, ip: str) -> None:
    _conn.execute(
        "UPDATE pcs SET hostname = ?, os = ?, ip = ?, last_seen = ? WHERE id = ?",
        (hostname, os_name, ip, time.time(), pc_id),
    )
    _conn.commit()


def set_last_seen(pc_id: str, ts: float) -> None:
    _conn.execute("UPDATE pcs SET last_seen = ? WHERE id = ?", (ts, pc_id))
    _conn.commit()


def add_log(pc_id: str, pc_name: str, action: str, status: str, detail: str, admin: str) -> dict:
    ts = time.time()
    cur = _conn.execute(
        "INSERT INTO command_log (ts, pc_id, pc_name, action, status, detail, admin) VALUES (?,?,?,?,?,?,?)",
        (ts, pc_id, pc_name, action, status, detail, admin),
    )
    _conn.commit()
    return {"id": cur.lastrowid, "ts": ts, "pc_id": pc_id, "pc_name": pc_name,
            "action": action, "status": status, "detail": detail, "admin": admin}


def recent_logs(limit: int = 50) -> list[dict]:
    rows = _conn.execute("SELECT * FROM command_log ORDER BY id DESC LIMIT ?", (limit,))
    return [dict(r) for r in rows]


# ---------------------------------------------------------------- rooms (doorway sensors)
def list_rooms() -> list[dict]:
    return [dict(r) for r in _conn.execute("SELECT * FROM rooms ORDER BY name COLLATE NOCASE")]


def get_room(room_id: str) -> dict | None:
    row = _conn.execute("SELECT * FROM rooms WHERE id = ?", (room_id,)).fetchone()
    return dict(row) if row else None


def create_room(room_id: str, name: str, token_hash: str) -> dict:
    """Raises sqlite3.IntegrityError if the room id already exists."""
    _conn.execute("INSERT INTO rooms (id, name, token_hash, created_at) VALUES (?, ?, ?, ?)",
                  (room_id, name, token_hash, time.time()))
    _conn.commit()
    return get_room(room_id)


def delete_room(room_id: str) -> bool:
    cur = _conn.execute("DELETE FROM rooms WHERE id = ?", (room_id,))
    _conn.commit()
    return cur.rowcount > 0
