"""Run from the server folder:  python -m unittest discover -s tests -v"""
import os
import tempfile
import time
import unittest

from app.occupancy import StateStore, validate


def payload(room="lab_01", boot="boot1", seq=1, sent=10000, **changes):
    p = dict(room_id=room, boot_id=boot, seq=seq, state="VACANCY_PENDING", occupied=None, people_count=0,
             entries=0, exits=0, vacancy_seconds=0.0, camera_fresh=True, reason="", sent_at=sent)
    p.update(changes)
    return p


class StoreTests(unittest.TestCase):
    def setUp(self):
        self.s = StateStore(ttl=10, vacancy_delay=20, wall_age=5)

    def ing(self, n, seq, **ch):
        return self.s.ingest("lab_01", "occupancy", payload(seq=seq, sent=10000 + n, **ch), n, 10000 + n)

    def test_server_confirmation(self):
        for t in range(0, 20, 2):
            self.assertTrue(self.ing(t, t + 1)[0])
            self.assertEqual(self.s.view(t)["lab_01"]["state"], "VACANCY_PENDING")
        self.assertTrue(self.ing(20, 21, state="VACANT_CANDIDATE", occupied=False)[0])
        v = self.s.view(20)["lab_01"]
        self.assertEqual(v["state"], "VACANT_CANDIDATE")
        self.assertFalse(v["allow_shutdown"])

    def test_pi_candidate_alone_is_not_enough(self):
        self.assertTrue(self.ing(0, 1, state="VACANT_CANDIDATE", occupied=False)[0])
        self.assertEqual(self.s.view(1)["lab_01"]["state"], "VACANCY_PENDING")     # server timer not done

    def test_timeout_clears_vacancy_timer(self):
        self.ing(0, 1)
        self.assertEqual(self.s.view(11)["lab_01"]["state"], "UNKNOWN")
        self.ing(12, 2)
        self.assertEqual(self.s.view(12)["lab_01"]["server_zero_seconds"], 0)

    def test_gap_detected_even_without_view(self):
        self.ing(0, 1)
        self.ing(12, 2)
        self.assertEqual(self.s.view(12)["lab_01"]["server_zero_seconds"], 0)

    def test_duplicate_does_not_extend_freshness(self):
        self.ing(0, 1)
        self.assertFalse(self.ing(9, 1)[0])
        self.assertEqual(self.s.view(11)["lab_01"]["state"], "UNKNOWN")

    def test_stale_future_and_room_mismatch(self):
        self.assertFalse(self.s.ingest("lab_01", "occupancy", payload(sent=9990), 0, 10000)[0])
        self.assertFalse(self.s.ingest("lab_01", "occupancy", payload(sent=10020), 0, 10000)[0])
        self.assertFalse(self.s.ingest("lab_01", "occupancy", payload(room="lab_02"), 0, 10000)[0])

    def test_invalid_payloads(self):
        self.assertFalse(validate({}))
        self.assertFalse(self.ing(0, 1, occupied=True)[0])
        self.assertFalse(self.ing(0, 1, state="OCCUPIED", people_count=0, occupied=True)[0])
        self.assertFalse(self.ing(0, 1, state=[])[0])

    def test_offline_and_boot_change(self):
        self.ing(0, 1)
        self.s.mark_offline("lab_01", "boot1")
        v = self.s.view(1)["lab_01"]
        self.assertEqual((v["state"], v["reason"]), ("UNKNOWN", "device_offline"))
        self.s.ingest("lab_01", "occupancy", payload(boot="boot2", seq=1, sent=10002), 2, 10002)
        self.assertFalse(self.s.ingest("lab_01", "occupancy", payload(boot="boot1", seq=9, sent=10003), 3, 10003)[0])
        self.s.mark_offline("lab_01", "boot1")                       # old boot cannot invalidate the new one
        self.assertNotEqual(self.s.view(3)["lab_01"]["state"], "UNKNOWN")

    def test_occupied_resets_confirmation(self):
        self.ing(0, 1)
        self.ing(5, 2, state="OCCUPIED", people_count=1, occupied=True)
        self.assertEqual(self.s.view(5)["lab_01"]["state"], "OCCUPIED")
        self.ing(6, 3)
        self.assertEqual(self.s.view(6)["lab_01"]["server_zero_seconds"], 0)


class EndToEnd(unittest.TestCase):
    """Sensor + admin over real WebSockets against the FastAPI app (in-process)."""

    @classmethod
    def setUpClass(cls):
        from app.security import hash_password
        os.environ.update(ADMIN_PASSWORD_HASH=hash_password("pw"), JWT_SECRET="x" * 40,
                          DB_PATH=os.path.join(tempfile.mkdtemp(), "t.db"))
        from fastapi.testclient import TestClient
        from app.main import app
        cls.client = TestClient(app)
        cls.client.__enter__()
        tok = cls.client.post("/api/login", json={"username": "admin", "password": "pw"}).json()["token"]
        cls.H = {"Authorization": "Bearer " + tok}
        cls.tok = tok

    @classmethod
    def tearDownClass(cls):
        cls.client.__exit__(None, None, None)

    def make_room(self, rid):
        r = self.client.post("/api/rooms", json={"room_id": rid, "name": rid.title()}, headers=self.H)
        self.assertEqual(r.status_code, 201)
        return r.json()["token"]

    def hello(self, ws, rid, token, boot="bootA"):
        ws.send_json({"type": "hello", "room_id": rid, "token": token, "boot_id": boot})
        return ws.receive_json()

    def occ(self, ws, rid, seq, boot="bootA", **ch):
        ws.send_json({"type": "occupancy", "payload": payload(room=rid, boot=boot, seq=seq, sent=time.time(), **ch)})
        return ws.receive_json()

    def rooms(self):
        return {r["room_id"]: r for r in self.client.get("/api/rooms", headers=self.H).json()}

    def test_auth_required_and_duplicates(self):
        self.assertEqual(self.client.get("/api/rooms").status_code, 401)
        self.make_room("dup_room")
        r = self.client.post("/api/rooms", json={"room_id": "dup_room"}, headers=self.H)
        self.assertEqual(r.status_code, 409)
        self.assertEqual(self.client.post("/api/rooms", json={"room_id": "bad id!"}, headers=self.H).status_code, 422)

    def test_bad_token_rejected(self):
        self.make_room("r_bad")
        with self.client.websocket_connect("/ws/sensor") as ws:
            ws.send_json({"type": "hello", "room_id": "r_bad", "token": "nope", "boot_id": "b1"})
            with self.assertRaises(Exception):
                ws.receive_json()

    def test_flow_ack_unknown_on_disconnect(self):
        token = self.make_room("r_flow")
        self.assertEqual(self.rooms()["r_flow"]["reason"], "sensor_offline")
        with self.client.websocket_connect("/ws/sensor") as ws:
            self.assertEqual(self.hello(ws, "r_flow", token)["type"], "welcome")
            self.assertTrue(self.occ(ws, "r_flow", 1, state="OCCUPIED", people_count=2, occupied=True,
                                     entries=2)["ok"])
            r = self.rooms()["r_flow"]
            self.assertEqual((r["state"], r["people_count"], r["connected"]), ("OCCUPIED", 2, True))
            self.assertFalse(r["allow_shutdown"])
            dup = self.occ(ws, "r_flow", 1, state="OCCUPIED", people_count=2, occupied=True)
            self.assertFalse(dup["ok"])
            self.assertEqual(dup["detail"], "duplicate/out-of-order")
            # a sensor cannot report for another room, or under another boot id
            self.assertFalse(self.occ(ws, "other_room", 2)["ok"])
            self.assertFalse(self.occ(ws, "r_flow", 3, boot="bootB")["ok"])
            # clock skew is reported
            ws.send_json({"type": "occupancy", "payload": payload(room="r_flow", boot="bootA", seq=4, sent=time.time() - 60)})
            self.assertEqual(ws.receive_json()["detail"], "stale or unsynchronized timestamp")
        r = self.rooms()["r_flow"]                                   # connection closed => UNKNOWN
        self.assertEqual((r["state"], r["connected"], r["reason"]), ("UNKNOWN", False, "device_offline"))

    def test_admin_ws_gets_rooms(self):
        self.make_room("r_admin")
        with self.client.websocket_connect("/ws/admin") as adm:
            adm.send_json({"type": "auth", "token": self.tok})
            snap = adm.receive_json()
            self.assertEqual(snap["type"], "snapshot")
            self.assertIn("r_admin", [r["room_id"] for r in snap["rooms"]])

    def test_delete_room(self):
        token = self.make_room("r_del")
        self.assertEqual(self.client.delete("/api/rooms/r_del", headers=self.H).status_code, 200)
        self.assertNotIn("r_del", self.rooms())
        with self.client.websocket_connect("/ws/sensor") as ws:
            ws.send_json({"type": "hello", "room_id": "r_del", "token": token, "boot_id": "b1"})
            with self.assertRaises(Exception):
                ws.receive_json()


if __name__ == "__main__":
    unittest.main(verbosity=2)
