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

Sign in, press **Add PC**, enter a name. You get a `pc_id` and a `token` (shown once, only its hash is stored).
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

Adding another command (e.g. restart) = add it to `Action` in `server/app/main.py`, to `copy`/`actionLabel` in `frontend/app.js`, and a button in `index.html`.
