import asyncio
import time
from collections import Counter

import httpx

BASE_URL = "http://localhost:8000"

USERNAME = "benchmarku"
PASSWORD = "benchmark"

TOTAL_EVENTS = 10000
CONCURRENCY = 5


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


async def send_event(client, token, event_id):

    payload = {
        "source": f"192.168.1.{event_id % 255}",
        "severity": "HIGH",
        "message": "failed_login",
    }

    start = time.perf_counter()

    try:

        response = await client.post(
            f"{BASE_URL}/events/ingest",
            headers={
                "Authorization": f"Bearer {token}"
            },
            json=payload,
        )

        latency = (
            time.perf_counter()
            - start
        ) * 1000

        return (
            latency,
            response.status_code,
            response.text,
        )

    except Exception as e:

        latency = (
            time.perf_counter()
            - start
        ) * 1000

        return (
            latency,
            "EXCEPTION",
            str(e),
        )


async def worker(client, token, semaphore, event_id):

    async with semaphore:
        return await send_event(
            client,
            token,
            event_id,
        )


async def main():

    semaphore = asyncio.Semaphore(
        CONCURRENCY
    )

    async with httpx.AsyncClient(
        timeout=120
    ) as client:

        token = await login(client)

        start = time.perf_counter()

        tasks = [
            worker(
                client,
                token,
                semaphore,
                i,
            )
            for i in range(TOTAL_EVENTS)
        ]

        results = await asyncio.gather(
            *tasks
        )

        total = (
            time.perf_counter()
            - start
        )

    latencies = [
        r[0]
        for r in results
    ]

    status_counts = Counter(
        r[1]
        for r in results
    )

    print()
    print("=" * 60)
    print(f"Events sent : {TOTAL_EVENTS}")
    print()

    print("Status Code Summary")
    print("-------------------")

    for status in sorted(
        status_counts,
        key=str,
    ):
        print(
            f"{status}: {status_counts[status]}"
        )

    print()

    print(
        f"Total time          : {total:.2f} s"
    )

    print(
        f"Throughput          : {TOTAL_EVENTS / total:.2f} req/s"
    )

    print(
        f"Average API latency : {sum(latencies)/len(latencies):.2f} ms"
    )

    print("=" * 60)

    failed = [
        r
        for r in results
        if r[1] != 202
    ]

    if failed:

        print()
        print("First failed request")
        print("--------------------")
        print(
            f"Status : {failed[0][1]}"
        )
        print(
            f"Body   : {failed[0][2]}"
        )


if __name__ == "__main__":
    asyncio.run(main())