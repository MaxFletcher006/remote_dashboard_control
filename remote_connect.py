import websocket
import ssl 
import os 
import dotenv

dotenv.load_dotenv()

VPS_IP = os.getenv("VPS_IP")

ws = websocket.WebSocket()

try:
    ws.connect(
        f"wss://{VPS_IP}:8765",
        sslopt={
            "cert_reqs": ssl.CERT_NONE
        }
    )

    print("Connected securely to VPS!")
    ws.send("Hello, From my PC!")

    response = ws.recv()
    print("Response:", response)

except Exception as e:
    print("Error:",e)

finally:
    ws.close()

