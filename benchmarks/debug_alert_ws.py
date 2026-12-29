import asyncio
import os
from urllib.parse import urlparse

import websockets


DEFAULT_WS_URL = "ws://localhost:8000/ws/alerts"


async def main():
    token = os.getenv("LIGHTHOUSE_TOKEN")
    if not token:
        raise SystemExit("Set LIGHTHOUSE_TOKEN to a valid JWT access token.")

    url = os.getenv("LIGHTHOUSE_WS_URL", DEFAULT_WS_URL)
    parsed_url = urlparse(url)
    if parsed_url.scheme not in ("ws", "wss") or not parsed_url.netloc:
        raise SystemExit(
            "LIGHTHOUSE_WS_URL must be an absolute ws:// or wss:// URL."
        )

    try:
        async with websockets.connect(
            url,
            additional_headers={"Authorization": f"Bearer {token}"},
            open_timeout=10,
        ) as ws:
            print("Connected. Waiting for alert messages...")
            async for message in ws:
                print(message)
    except websockets.exceptions.WebSocketException as exc:
        raise SystemExit(
            f"WebSocket connection failed ({type(exc).__name__})."
        ) from None
    except OSError:
        raise SystemExit(
            "Could not connect to the configured WebSocket endpoint."
        ) from None


if __name__ == "__main__":
    asyncio.run(main())
