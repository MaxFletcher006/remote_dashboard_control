"""Doorway occupancy: payload validation and per-room state with server-side vacancy confirmation.

SHADOW MODE: this module only reports. Nothing here ever operates a PC, a relay or a light.
Ported from the MQTT version (mqtt_state.py + server.validate) with the same safety rules:
  * a duplicate / out-of-order / old-boot message is rejected and never extends freshness
  * sender timestamps must be within `wall_age` seconds of the server clock (keep NTP running)
  * no message for `ttl` seconds, or the sensor disconnecting, makes the room UNKNOWN
  * "vacant" needs uninterrupted fresh zero evidence on BOTH the Pi and the server timer
"""
import math
import re
import threading

ROOM_RE = re.compile(r"[A-Za-z0-9_-]{1,64}")
STATES = {"UNKNOWN", "OCCUPIED", "VACANCY_PENDING", "VACANT_CANDIDATE"}
FIELDS = {"room_id", "boot_id", "seq", "state", "occupied", "people_count", "entries", "exits",
          "vacancy_seconds", "camera_fresh", "reason"}


def valid_room(room):
    return isinstance(room, str) and bool(ROOM_RE.fullmatch(room))


def validate(p):
    if not isinstance(p, dict) or set(p) != FIELDS:
        return False
    if not all(isinstance(p[k], str) and ROOM_RE.fullmatch(p[k]) for k in ("room_id", "boot_id")):
        return False
    if not isinstance(p["state"], str) or p["state"] not in STATES:
        return False
    if any(type(p[k]) is not int or p[k] < 0 for k in ("seq", "entries", "exits")):
        return False
    n = p["people_count"]
    if n is not None and (type(n) is not int or n < 0):
        return False
    if type(p["camera_fresh"]) is not bool or not isinstance(p["reason"], str) or len(p["reason"]) > 200:
        return False
    if type(p["vacancy_seconds"]) not in (int, float) or not 0 <= p["vacancy_seconds"] <= 10 ** 9:
        return False
    expected = True if p["state"] == "OCCUPIED" else False if p["state"] == "VACANT_CANDIDATE" else None
    if p["occupied"] is not expected:
        return False
    if p["state"] == "OCCUPIED" and (n is None or n <= 0 or not p["camera_fresh"]):
        return False
    if p["state"] == "VACANT_CANDIDATE" and (n != 0 or not p["camera_fresh"] or p["reason"]):
        return False
    return True


class StateStore:
    def __init__(self, ttl=10, vacancy_delay=600, wall_age=5):
        if ttl <= 0 or vacancy_delay < 0 or wall_age <= 0:
            raise ValueError("invalid time configuration")
        self.ttl, self.delay, self.wall_age = ttl, vacancy_delay, wall_age
        self.rooms = {}
        self.retired = {}
        self.lock = threading.Lock()

    def ingest(self, room, kind, p, now, wall):
        """kind: 'occupancy' or 'availability'. `now` is server monotonic receipt time,
        `wall` is server wall-clock time (compared with the sender's sent_at)."""
        if kind not in ("occupancy", "availability") or not valid_room(room):
            return False, "invalid message"
        if not isinstance(p, dict) or p.get("room_id") != room:
            return False, "room mismatch"
        if not valid_room(p.get("boot_id")):
            return False, "invalid boot id"
        with self.lock:
            r = self.rooms.get(room)
            retired = self.retired.setdefault(room, set())
            if p["boot_id"] in retired:
                return False, "retired boot"
            if kind == "availability":
                if set(p) != {"room_id", "boot_id", "status"} or p["status"] not in ("online", "offline"):
                    return False, "invalid availability"
                if p["status"] == "offline" and r and r["boot"] == p["boot_id"]:
                    r.update(valid=False, zero_since=None, reason="device_offline")
                # Online is not evidence of occupancy. A different boot's offline notice
                # cannot invalidate a known active boot.
                return True, p["status"]
            sent = p.get("sent_at")
            if type(sent) not in (int, float) or not math.isfinite(sent) or abs(wall - sent) > self.wall_age:
                return False, "stale or unsynchronized timestamp"
            body = dict(p)
            body.pop("sent_at")
            if not validate(body):
                return False, "invalid payload"
            if r and r["boot"] == p["boot_id"] and p["seq"] <= r["seq"]:
                return False, "duplicate/out-of-order"
            same = bool(r and r["boot"] == p["boot_id"])
            if r and not same:
                retired.add(r["boot"])
            eligible = (p["state"] in ("VACANCY_PENDING", "VACANT_CANDIDATE") and
                        p["people_count"] == 0 and p["camera_fresh"] and not p["reason"])
            prior_zero = (same and r["valid"] and now - r["received"] <= self.ttl and r["zero_since"] is not None)
            zero_since = (r["zero_since"] if prior_zero else now) if eligible else None
            self.rooms[room] = dict(boot=p["boot_id"], seq=p["seq"], received=now, valid=True,
                                    payload=p.copy(), zero_since=zero_since, reason="")
            return True, "accepted"

    def mark_offline(self, room, boot_id, now=0.0, wall=0.0):
        """The sensor's connection ended (or it said goodbye). Equivalent of the MQTT last-will."""
        return self.ingest(room, "availability",
                           {"room_id": room, "boot_id": boot_id, "status": "offline"}, now, wall)

    def forget(self, room):
        with self.lock:
            self.rooms.pop(room, None)
            self.retired.pop(room, None)

    def view(self, now):
        result = {}
        with self.lock:
            for rid, r in self.rooms.items():
                p = r["payload"].copy()
                age = max(0, now - r["received"])
                if not r["valid"] or age > self.ttl:
                    # Expire before a reconnect can inherit the prior zero timer.
                    if age > self.ttl and r["valid"]:
                        r.update(valid=False, zero_since=None, reason="heartbeat_timeout")
                    p.update(state="UNKNOWN", occupied=None, people_count=None, camera_fresh=False,
                             reason=r["reason"], vacancy_seconds=0)
                elif p["state"] in ("VACANCY_PENDING", "VACANT_CANDIDATE"):
                    elapsed = 0 if r["zero_since"] is None else max(0, now - r["zero_since"])
                    confirmed = (p["state"] == "VACANT_CANDIDATE" and r["zero_since"] is not None
                                 and elapsed >= self.delay)
                    p.update(state="VACANT_CANDIDATE" if confirmed else "VACANCY_PENDING",
                             occupied=False if confirmed else None, server_zero_seconds=round(elapsed, 2))
                p.update(last_message_age_s=round(age, 2), allow_shutdown=False, vacancy_delay=self.delay)
                result[rid] = p
        return result
