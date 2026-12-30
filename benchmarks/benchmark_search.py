import argparse
import os
import statistics
import time
from urllib.parse import urlparse

import httpx


DEFAULT_BASE_URL = os.getenv(
    "LIGHTHOUSE_BENCHMARK_URL",
    "http://localhost:8000",
)


def positive_int(value: str) -> int:
    try:
        parsed = int(value)
    except ValueError as exc:
        raise argparse.ArgumentTypeError("must be an integer") from exc
    if parsed < 1:
        raise argparse.ArgumentTypeError("must be greater than zero")
    return parsed


def parse_args():
    parser = argparse.ArgumentParser(
        description="Compare authenticated PostgreSQL and Elasticsearch search latency."
    )
    parser.add_argument("--base-url", default=DEFAULT_BASE_URL)
    parser.add_argument(
        "--iterations",
        type=positive_int,
        default=os.getenv("LIGHTHOUSE_SEARCH_BENCHMARK_ITERATIONS", "100"),
    )
    args = parser.parse_args()
    parsed_url = urlparse(args.base_url)
    if parsed_url.scheme not in ("http", "https") or not parsed_url.netloc:
        parser.error("--base-url must be an absolute http:// or https:// URL")
    return args


def average_latency(client, endpoint: str, headers: dict, iterations: int) -> float:
    samples = []
    for _ in range(iterations):
        started = time.perf_counter()
        response = client.get(endpoint, headers=headers)
        response.raise_for_status()
        samples.append((time.perf_counter() - started) * 1000)
    return statistics.fmean(samples)


def main():
    args = parse_args()
    username = os.getenv("LIGHTHOUSE_BENCHMARK_USERNAME")
    password = os.getenv("LIGHTHOUSE_BENCHMARK_PASSWORD")
    if not username or not password:
        raise SystemExit(
            "Set LIGHTHOUSE_BENCHMARK_USERNAME and "
            "LIGHTHOUSE_BENCHMARK_PASSWORD in the environment."
        )

    with httpx.Client(base_url=args.base_url, timeout=30) as client:
        login_response = client.post(
            "/auth/login",
            data={"username": username, "password": password},
        )
        login_response.raise_for_status()
        token = login_response.json()["access_token"]
        headers = {"Authorization": f"Bearer {token}"}

        postgres_latency = average_latency(
            client,
            "/events?severity=HIGH&limit=20",
            headers,
            args.iterations,
        )
        elastic_latency = average_latency(
            client,
            "/events/search?severity=HIGH&limit=20",
            headers,
            args.iterations,
        )

    print(f"Iterations per endpoint: {args.iterations}")
    print(f"Average PostgreSQL event-list latency: {postgres_latency:.2f} ms")
    print(f"Average Elasticsearch search latency: {elastic_latency:.2f} ms")


if __name__ == "__main__":
    main()
