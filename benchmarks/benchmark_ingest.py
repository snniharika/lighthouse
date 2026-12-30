import asyncio
import math
import os
from collections import Counter
from time import perf_counter

import httpx


BASE_URL = os.getenv("LIGHTHOUSE_BENCHMARK_URL", "http://localhost:8000")
USERNAME = os.getenv("LIGHTHOUSE_BENCHMARK_USERNAME")
PASSWORD = os.getenv("LIGHTHOUSE_BENCHMARK_PASSWORD")


def positive_int_env(name: str, default: int) -> int:
    value = os.getenv(name, str(default))
    try:
        parsed = int(value)
    except ValueError as exc:
        raise SystemExit(f"{name} must be a positive integer.") from exc
    if parsed < 1:
        raise SystemExit(f"{name} must be a positive integer.")
    return parsed


TOTAL_EVENTS = positive_int_env("LIGHTHOUSE_BENCHMARK_EVENTS", 10000)
CONCURRENCY = positive_int_env("LIGHTHOUSE_BENCHMARK_CONCURRENCY", 5)


def percentile(values, percentile_value):
    ordered = sorted(values)
    if not ordered:
        return None
    index = max(0, math.ceil(percentile_value * len(ordered)) - 1)
    return ordered[index]


async def login(client):
    if not USERNAME or not PASSWORD:
        raise RuntimeError(
            "Set LIGHTHOUSE_BENCHMARK_USERNAME and "
            "LIGHTHOUSE_BENCHMARK_PASSWORD in the environment"
        )
    response = await client.post(
        f"{BASE_URL}/auth/login",
        data={"username": USERNAME, "password": PASSWORD},
    )
    response.raise_for_status()
    return response.json()["access_token"]


async def send_event(client, token, semaphore, event_number):
    payload = {
        "source": f"benchmark-{event_number}",
        "severity": "HIGH",
        "message": "failed_login",
    }
    async with semaphore:
        started = perf_counter()
        try:
            response = await client.post(
                f"{BASE_URL}/events/ingest",
                headers={"Authorization": f"Bearer {token}"},
                json=payload,
            )
            return (perf_counter() - started) * 1000, response.status_code
        except httpx.HTTPError:
            return (perf_counter() - started) * 1000, "ERROR"


async def main():
    if TOTAL_EVENTS < 1 or CONCURRENCY < 1:
        raise ValueError("Event count and concurrency must be positive")

    semaphore = asyncio.Semaphore(CONCURRENCY)
    async with httpx.AsyncClient(timeout=120) as client:
        token = await login(client)
        started = perf_counter()
        results = await asyncio.gather(
            *(
                send_event(client, token, semaphore, event_number)
                for event_number in range(TOTAL_EVENTS)
            )
        )
        elapsed = perf_counter() - started

    request_latencies = [latency for latency, _status in results]
    accepted_latencies = [
        latency for latency, status in results if status == 202
    ]
    status_counts = Counter(status for _latency, status in results)
    accepted = status_counts.get(202, 0)
    print(f"Requests: {TOTAL_EVENTS}; elapsed: {elapsed:.3f}s")
    print(f"HTTP accepted: {accepted}; acceptance throughput: {accepted / elapsed:.2f} events/s")
    print(f"HTTP status counts: {dict(status_counts)}")
    for label, value in (("p50", 0.50), ("p95", 0.95), ("p99", 0.99)):
        measured = percentile(accepted_latencies, value)
        if measured is not None:
            print(f"Accepted request latency {label}: {measured:.2f} ms")
        measured = percentile(request_latencies, value)
        if measured is not None:
            print(f"All request response latency {label}: {measured:.2f} ms")


if __name__ == "__main__":
    asyncio.run(main())
