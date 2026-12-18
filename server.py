import asyncio
import ssl
import websockets

ssl_context = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
ssl_context.load_cert_chain(
    certfile="cert.pem",
    keyfile="key.pem"
)

async def handler(websocket):
    print("Client connected!")

    async for message in websocket:
        print("Received:", message)
        await websocket.send(f"VPS received: {message}")

async def main():
    async with websockets.serve(
        handler,
        "0.0.0.0",
        8765,
        ssl=ssl_context
    ):
        print("WSS server running on port 8765")
        await asyncio.Future()

asyncio.run(main())    