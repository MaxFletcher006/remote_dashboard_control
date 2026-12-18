import asyncio
import ssl
import websockets

ssl_context = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
ssl_context.load_cert_chain("cert.pem", "key.pem")

connected_clients = set()

async def receive_messages(ws):
    async for message in ws:
        print(f"\nClient: {message}")

        await ws.send(f"VPS received: {message}")

async def send_messages(ws):
    while True:
        message = await asyncio.to_thread(input, "VPS: ")

        if message.lower() == "exit":
            break

        await ws.send(message)

async def handler(ws):
    print("Client connected!")
    connected_clients.add(ws)

    try:
        await asyncio.gather(
            receive_messages(ws),
            send_messages(ws)
        )
    except websockets.ConnectionClosed:
        print("Client disconnected!")
    finally:
        connected_clients.discard(ws)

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