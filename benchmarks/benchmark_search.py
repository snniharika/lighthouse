import time
import requests

BASE_URL = "http://localhost:8000"

USERNAME = "benchmarku"
PASSWORD = "benchmark"

ITERATIONS = 100


def login():

    response = requests.post(
        f"{BASE_URL}/auth/login",
        data={
            "username": USERNAME,
            "password": PASSWORD,
        },
    )

    response.raise_for_status()

    return response.json()["access_token"]


def benchmark(url, headers):

    total = 0

    for _ in range(ITERATIONS):

        start = time.perf_counter()

        response = requests.get(
            url,
            headers=headers,
        )

        response.raise_for_status()

        total += time.perf_counter() - start

    return (total / ITERATIONS) * 1000


def main():

    token = login()

    headers = {
        "Authorization": f"Bearer {token}"
    }

    postgres_latency = benchmark(
        f"{BASE_URL}/events?severity=HIGH",
        headers,
    )

    elastic_latency = benchmark(
        f"{BASE_URL}/events/search?severity=HIGH",
        headers,
    )

    print()

    print("=" * 60)

    print(
        f"Average PostgreSQL search latency    : {postgres_latency:.2f} ms"
    )

    print(
        f"Average Elasticsearch search latency : {elastic_latency:.2f} ms"
    )

    print("=" * 60)


if __name__ == "__main__":
    main()