# Lab PC Control: server and admin dashboard

FastAPI server + vanilla Vue 3 frontend (no build step). The server serves the frontend itself.

## Run

```bash
cd server
python -m venv .venv && source .venv/bin/activate
pip install -r requirements.txt
cp .env.example .env
python -m app.security                                   # paste the printed line into .env
python -c "import secrets; print(secrets.token_urlsafe(48))"   # use as JWT_SECRET
uvicorn app.main:app --host 127.0.0.1 --port 8000 --proxy-headers --forwarded-allow-ips="127.0.0.1"
```

Put nginx (or Caddy) with TLS in front so both browsers and PCs use `https://` / `wss://`.

```nginx
server {
    listen 443 ssl http2;
    server_name lab.example.com;
    # ssl_certificate ... (certbot)

    location /ws/ {
        proxy_pass http://127.0.0.1:8000;
        proxy_http_version 1.1;
        proxy_set_header Upgrade $http_upgrade;
        proxy_set_header Connection "upgrade";
        proxy_set_header Host $host;
        proxy_set_header X-Forwarded-For $proxy_add_x_forwarded_for;
        proxy_read_timeout 3600s;
    }
    location / {
        proxy_pass http://127.0.0.1:8000;
        proxy_set_header Host $host;
        proxy_set_header X-Forwarded-For $proxy_add_x_forwarded_for;
    }
}
```

## Adding a PC

Sign in, press **Компьютер нэмэх** (Add PC), enter a name. You get a `pc_id` and a `token` (shown once, only its hash is stored).
Those two values go into the PC client's config.

## PC client protocol (for the next step)

The client connects to `wss://lab.example.com/ws/agent` when the PC starts and reconnects forever with backoff.
All messages are JSON text frames.

| Direction | Message |
|---|---|
| client → server (first, within 10 s) | `{"type":"hello","pc_id":"pc-1a2b3c4d","token":"...","hostname":"LAB2-14","os":"Windows 11","ip":"192.168.1.44"}` |
| server → client | `{"type":"welcome","heartbeat_interval":20}` |
| client → server (every `heartbeat_interval` s) | `{"type":"heartbeat"}` → server replies `{"type":"heartbeat_ack"}` |
| server → client | `{"type":"command","id":"<uuid>","action":"lock" \| "sleep" \| "shutdown"}` |
| client → server | `{"type":"ack","id":"<uuid>","ok":true}` or `{"type":"ack","id":"<uuid>","ok":false,"error":"reason"}` |

Rules for the client:
- Send the **ack first, then execute** the command (shutdown and sleep kill the connection).
- Close codes: `4401` bad credentials (don't retry fast), `4000` replaced by a newer connection, `4408` heartbeat timeout.
- The server drops a client with no heartbeat or ack for `HEARTBEAT_TIMEOUT` seconds (default 60).

## API summary

| Method | Path | Purpose |
|---|---|---|
| POST | `/api/login` | `{username,password}` → `{token}` (JWT) |
| GET | `/api/pcs` | list PCs with online state |
| POST | `/api/pcs` | register PC → `{pc_id, token}` |
| DELETE | `/api/pcs/{id}` | remove PC and disconnect it |
| POST | `/api/commands` | `{pc_ids:[...], action}` → per-PC results |
| GET | `/api/logs` | recent command history |
| WS | `/ws/admin` | first message `{"type":"auth","token":"<jwt>"}`, then live `snapshot`, `pc_update`, `pc_removed`, `log` events |
| WS | `/ws/agent` | PC client socket (above) |

Adding another command (e.g. restart) = add it to `Action` in `server/app/main.py`, to `dialogCopy`/`actionLabel` in `frontend/app.js`, and a button in `index.html`.

## Rooms: doorway occupancy (shadow mode)

A Raspberry Pi doorway counter (see the separate `doorway-pi` package) reports how many people are in a room.
The dashboard shows it in the **Өрөөний ашиглалт** (Rooms) panel. **It only displays.** Nothing here ever shuts a PC down.

Optional `.env` settings (defaults shown):
```
OCCUPANCY_TTL=10        # a room becomes UNKNOWN after this many seconds of silence
VACANCY_SECONDS=600     # server-side uninterrupted-empty time before "Likely empty" (use 10 only for demos)
WALL_AGE=5              # max clock difference between Pi and server (keep NTP on both)
```

Add a room: **Өрөөний мэдрэгч нэмэх** (Add room sensor) in the dashboard gives a room ID and token (shown once) for the Pi.

Sensor protocol, `wss://HOST/ws/sensor`, JSON text frames:

| Direction | Message |
|---|---|
| Pi → server (first, within 10 s) | `{"type":"hello","room_id":"lab_01","token":"...","boot_id":"<new random id per Pi start>"}` |
| server → Pi | `{"type":"welcome","ttl":10}` |
| Pi → server (every 2 s and on change) | `{"type":"occupancy","payload":{room_id,boot_id,seq,sent_at,state,occupied,people_count,entries,exits,vacancy_seconds,camera_fresh,reason}}` |
| server → Pi | `{"type":"ack","seq":N,"ok":true,"detail":"accepted"}` (or `ok:false` with the reason) |
| Pi → server (clean stop) | `{"type":"offline"}` |

Rules enforced by the server: a duplicate, out-of-order or old-boot message is rejected; `sent_at` must be within
`WALL_AGE` seconds of the server clock; a sensor can only report for its own room and boot; losing the connection or
10 s of silence makes the room UNKNOWN (never "empty"); "Likely empty" needs the Pi's own timer **and** an
uninterrupted fresh server-side timer. State is kept in memory, so a server restart starts from UNKNOWN.

| Method | Path | Purpose |
|---|---|---|
| GET | `/api/rooms` | rooms with live occupancy |
| POST | `/api/rooms` | `{room_id,name}` → `{token}` (shown once) |
| DELETE | `/api/rooms/{room_id}` | remove room, disconnect sensor |

Tests: `cd server && python -m unittest discover -s tests -v`
