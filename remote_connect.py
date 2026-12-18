import asyncio
import ssl
import os
import dotenv
import websockets

dotenv.load_dotenv()

VPS_IP = os.getenv("VPS_IP")

async def main():
    uri = f"wss://{VPS_IP}:8765"

    ssl_context = ssl.create_default_context()
    ssl_context.check_hostname = False
    ssl_context.verify_mode = ssl.CERT_NONE

    async with websockets.connect(
        uri,
        ssl=ssl_context
    ) as ws:

        print("Connected to VPS!")

        async def receive():
            async for message in ws:
                print(f"\nVPS: {message}")

        async def send():
            while True:
                message = await asyncio.to_thread(
                    input, "You: "
                )

                if message.lower() == "exit":
                    break

                await ws.send(message)

        await asyncio.gather(receive(), send())

asyncio.run(main())