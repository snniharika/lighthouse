import asyncio
import websockets

WS_URL = "ws://localhost:8000/ws/alerts"

async def main():
    async with websockets.connect(WS_URL) as ws:
        print("Connected.")
        print()

        while True:
            msg = await ws.recv()
            print(msg)

asyncio.run(main())