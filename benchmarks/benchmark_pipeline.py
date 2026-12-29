import asyncio
import json
import statistics
import time

import httpx
import websockets

BASE_URL = "http://localhost:8000"
WS_URL = "ws://localhost:8000/ws/alerts"

USERNAME = "benchmarku"
PASSWORD = "benchmark"

ITERATIONS = 100

latencies = []


async def login(client):
    response = await client.post(
        f"{BASE_URL}/auth/login",
        data={
            "username": USERNAME,
            "password": PASSWORD,
        },
    )

    response.raise_for_status()

    return response.json()["access_token"]


async def main():

    async with httpx.AsyncClient(timeout=30) as client:

        token = await login(client)

        async with websockets.connect(
            WS_URL,
            additional_headers={"Authorization": f"Bearer {token}"},
        ) as websocket:

            for i in range(ITERATIONS):

                payload = {
                    "source": f"pipeline-{i}",
                    "severity": "HIGH",
                    "message": "failed_login",
                }

                start = time.perf_counter()

                response = await client.post(
                    f"{BASE_URL}/events/ingest",
                    headers={
                        "Authorization": f"Bearer {token}"
                    },
                    json=payload,
                )

                response.raise_for_status()

                while True:

                    message = await websocket.recv()

                    alert = json.loads(message)

                    if (
                        alert.get("source_identifier")
                        == payload["source"]
                    ):
                        latencies.append(
                            (time.perf_counter() - start)
                            * 1000
                        )
                        break


asyncio.run(main())

latencies.sort()

print()
print("=" * 60)
print(f"Samples : {len(latencies)}")
print(f"Average : {statistics.mean(latencies):.2f} ms")
print(f"Median  : {statistics.median(latencies):.2f} ms")
print(f"Min     : {min(latencies):.2f} ms")
print(f"Max     : {max(latencies):.2f} ms")
print(f"P95     : {latencies[int(len(latencies)*0.95)]:.2f} ms")
print("=" * 60)