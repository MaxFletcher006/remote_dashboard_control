import asyncio
import ssl
import websockets

ssl_context = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
ssl_context.load_cert_chain("cert.pem", "key.pem")

async def handler(websocket):
    print("Client connected!")

    try:
        async for message in websocket:
            print(f"Client says: {message}")

            response = f"VPS received: {message}"
            await websocket.send(response)

            print(f"Sent: {response}")

    except websockets.ConnectionClosed:
        print("Client disconnected!")

async def main():
    async with websockets.serve(
        handler,
        "0.0.0.0",
        8765,
        ssl=ssl_context
    ):
        print("WSS server running!")
        await asyncio.Future()

asyncio.run(main())