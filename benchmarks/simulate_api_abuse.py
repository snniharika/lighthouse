import argparse
import asyncio
from collections import Counter
import os
from time import perf_counter

import httpx


def positive_int(value: str) -> int:
    parsed = int(value)
    if parsed < 1:
        raise argparse.ArgumentTypeError("must be a positive integer")
    return parsed


def positive_float(value: str) -> float:
    parsed = float(value)
    if parsed <= 0:
        raise argparse.ArgumentTypeError("must be a positive number")
    return parsed


async def send_requests(base_url: str, api_key: str, count: int, window: float):
    start = perf_counter()
    async with httpx.AsyncClient(timeout=30) as client:

        async def send_one(request_number: int) -> str:
            target_time = start + window * request_number / count
            delay = target_time - perf_counter()
            if delay > 0:
                await asyncio.sleep(delay)
            try:
                response = await client.get(
                    f"{base_url.rstrip('/')}/events",
                    headers={"Authorization": f"Bearer {api_key}"},
                )
                return str(response.status_code)
            except httpx.HTTPError:
                return "ERROR"

        statuses = await asyncio.gather(
            *(send_one(number) for number in range(count))
        )
    return Counter(statuses)


def main() -> None:
    parser = argparse.ArgumentParser(
        description=(
            "Send controlled authenticated API traffic to verify API-abuse "
            "detection. Requests are read-only GETs to /events."
        )
    )
    parser.add_argument(
        "--base-url",
        default=os.getenv("LIGHTHOUSE_API_BASE_URL", "http://localhost:8000"),
        help="Lighthouse API base URL (or LIGHTHOUSE_API_BASE_URL)",
    )
    parser.add_argument(
        "--requests",
        type=positive_int,
        default=101,
        help="request count; must exceed 100 to cross the default threshold",
    )
    parser.add_argument(
        "--window-seconds",
        type=positive_float,
        default=10,
        help="duration over which requests are sent (default: 10)",
    )
    args = parser.parse_args()
    api_key = os.getenv("LIGHTHOUSE_API_KEY")
    if not api_key:
        parser.error("set LIGHTHOUSE_API_KEY in the environment")
    if args.requests <= 100:
        parser.error("--requests must be greater than 100")

    print(
        f"Controlled API-abuse test: sending {args.requests} authenticated "
        f"GET /events requests over {args.window_seconds:g} seconds."
    )
    statuses = asyncio.run(
        send_requests(
            args.base_url,
            api_key,
            args.requests,
            args.window_seconds,
        )
    )
    print(f"Requests sent: {sum(statuses.values())}")
    print(f"Response status summary: {dict(sorted(statuses.items()))}")


if __name__ == "__main__":
    main()
