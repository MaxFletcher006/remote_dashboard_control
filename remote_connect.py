import websocket
import ssl
import os, dotenv

dotenv.load_dotenv()

VPS_IP = os.getenv("VPS_IP")

ws = websocket.create_connection(
    f"wss://{VPS_IP}:8765",
    sslopt={"cert_reqs": ssl.CERT_NONE},
    timeout=10
)

print("Connected!")

ws.send("Hello VPS!")

print("Waiting for response...")

try:
    response = ws.recv()
    print("Server response:", response)

except websocket.WebSocketTimeoutException:
    print("Server did not respond within 10 seconds")

ws.close()