import asyncio
import os
import websockets

WS_URL = "ws://localhost:8000/ws/alerts"


async def main():
    token = os.getenv("LIGHTHOUSE_TOKEN")
    if not token:
        raise SystemExit("Set LIGHTHOUSE_TOKEN to a valid JWT access token.")

    async with websockets.connect(
        WS_URL,
        additional_headers={"Authorization": f"Bearer {token}"},
    ) as ws:
        print("Connected.")
        print()

        while True:
            msg = await ws.recv()
            print(msg)

asyncio.run(main())