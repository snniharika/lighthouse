import asyncio
import math
import os
import time
import uuid
from collections import Counter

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


def positive_float_env(name: str, default: float) -> float:
    value = os.getenv(name, str(default))
    try:
        parsed = float(value)
    except ValueError as exc:
        raise SystemExit(f"{name} must be a positive number.") from exc
    if not math.isfinite(parsed) or parsed <= 0:
        raise SystemExit(f"{name} must be a positive number.")
    return parsed


ITERATIONS = positive_int_env("LIGHTHOUSE_BENCHMARK_EVENTS", 100)
CONCURRENCY = positive_int_env("LIGHTHOUSE_BENCHMARK_CONCURRENCY", 5)
COMPLETION_TIMEOUT = positive_float_env(
    "LIGHTHOUSE_BENCHMARK_COMPLETION_TIMEOUT",
    60,
)


def percentile(values, percentile_value):
    ordered = sorted(values)
    if not ordered:
        return None
    index = max(0, math.ceil(percentile_value * len(ordered)) - 1)
    return ordered[index]


def summarize_submissions(results):
    accepted = [result for result in results if result[1] == 202]
    event_ids = list(
        dict.fromkeys(
            event_id
            for _latency, _status, event_id in accepted
            if event_id is not None
        )
    )
    return {
        "submitted": len(results),
        "accepted": len(accepted),
        "failed": len(results) - len(accepted),
        "acceptance_latencies": [latency for latency, _status, _id in accepted],
        "event_ids": event_ids,
    }


def summarize_persisted_state(
    event_rows,
    outbox_rows,
    prior_outbox_attempts=(),
):
    state_counts = Counter(status for status, _attempts, _total in event_rows)
    event_attempts = sum(total for _status, _attempts, total in event_rows)
    event_retries = sum(
        1
        for _status, _attempts, kind, dedupe_key in outbox_rows
        if kind == "PROCESS_EVENT"
        and ":process:" in dedupe_key
        and dedupe_key.rsplit(":", 1)[-1].isdigit()
        and int(dedupe_key.rsplit(":", 1)[-1]) > 0
    )
    resolved_processing_attempts = 0
    failed_processing_attempts = 0

    for status, attempts, total_attempts_for_event in event_rows:
        prior_failed_attempts = max(total_attempts_for_event - attempts, 0)
        failed_processing_attempts += prior_failed_attempts
        if status == "PROCESSED":
            resolved_processing_attempts += total_attempts_for_event
            failed_processing_attempts += max(attempts - 1, 0)
        elif status in ("FAILED", "DEAD_LETTER"):
            resolved_processing_attempts += total_attempts_for_event
            failed_processing_attempts += attempts
        elif status == "PROCESSING":
            resolved_processing_attempts += max(
                total_attempts_for_event - 1, 0
            )
            failed_processing_attempts += max(attempts - 1, 0)
        elif status == "PENDING":
            resolved_processing_attempts += total_attempts_for_event

    outbox_state_counts = Counter(
        status for status, _attempts, _kind, _key in outbox_rows
    )
    outbox_attempts = sum(
        attempts for _status, attempts, _kind, _key in outbox_rows
    )
    outbox_retries = sum(
        max(attempts - 1, 0)
        for _status, attempts, _kind, _key in outbox_rows
    )
    prior_outbox_retries = sum(
        max(attempts - 1, 0)
        for attempts in prior_outbox_attempts
    )
    outbox_attempts += sum(prior_outbox_attempts)
    outbox_retries += prior_outbox_retries
    total_attempts = event_attempts + outbox_attempts
    total_retries = event_retries + outbox_retries

    return {
        "state_counts": state_counts,
        "outbox_state_counts": outbox_state_counts,
        "events_processed": state_counts["PROCESSED"],
        "events_failed": state_counts["FAILED"],
        "events_dead_lettered": state_counts["DEAD_LETTER"],
        "events_pending_or_processing": (
            state_counts["PENDING"] + state_counts["PROCESSING"]
        ),
        "event_attempts": event_attempts,
        "event_retries": event_retries,
        "outbox_attempts": outbox_attempts,
        "outbox_retries": outbox_retries,
        "outbox_dead_lettered": outbox_state_counts["DEAD_LETTER"],
        "total_attempts": total_attempts,
        "total_retries": total_retries,
        "retry_rate": (
            total_retries / total_attempts if total_attempts else None
        ),
        "resolved_processing_attempts": resolved_processing_attempts,
        "failed_processing_attempts": failed_processing_attempts,
        "processing_failure_rate": (
            failed_processing_attempts / resolved_processing_attempts
            if resolved_processing_attempts
            else None
        ),
    }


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


async def submit_event(client, token, semaphore, run_id, number):
    payload = {
        "source": f"pipeline-benchmark-{run_id}-{number}",
        "severity": "LOW",
        "message": "pipeline_benchmark",
    }
    async with semaphore:
        started = time.perf_counter()
        try:
            response = await client.post(
                f"{BASE_URL}/events/ingest",
                headers={"Authorization": f"Bearer {token}"},
                json=payload,
            )
            acceptance_ms = (time.perf_counter() - started) * 1000
            if response.status_code != 202:
                return acceptance_ms, response.status_code, None
            return acceptance_ms, response.status_code, response.json()["id"]
        except httpx.HTTPError:
            return (time.perf_counter() - started) * 1000, "ERROR", None


def wait_for_pipeline_completion(event_ids, timeout_seconds, benchmark_started):
    database_url = os.getenv("LIGHTHOUSE_BENCHMARK_DATABASE_URL")
    if not database_url:
        return None
    if not event_ids:
        return {
            "persisted": summarize_persisted_state([], []),
            "event_latencies": [],
            "outbox_latencies": [],
            "missing_events": 0,
            "pipeline_elapsed": 0,
            "timed_out": False,
        }

    import psycopg2

    event_latencies = []
    outbox_latencies = []
    event_rows = []
    outbox_state_counts = Counter()
    pipeline_elapsed = 0
    deadline = time.monotonic() + timeout_seconds
    complete = False
    with psycopg2.connect(database_url) as connection:
        with connection.cursor() as cursor:
            while True:
                cursor.execute(
                    """
                    SELECT processing_status, processing_attempts,
                           processing_attempts_total
                    FROM events
                    WHERE id = ANY(%s)
                    """,
                    (event_ids,),
                )
                event_rows = cursor.fetchall()
                state_counts = Counter(
                    status for status, _attempts, _total in event_rows
                )
                terminal_events = (
                    state_counts["PROCESSED"] + state_counts["DEAD_LETTER"]
                )

                cursor.execute(
                    """
                    SELECT status, count(*)
                    FROM outbox_messages
                    WHERE event_id = ANY(%s)
                    GROUP BY status
                    """,
                    (event_ids,),
                )
                outbox_state_counts = Counter(dict(cursor.fetchall()))
                outbox_total = sum(outbox_state_counts.values())
                outbox_terminal = (
                    outbox_state_counts["DISPATCHED"]
                    + outbox_state_counts["DEAD_LETTER"]
                )
                complete = (
                    len(event_rows) == len(event_ids)
                    and terminal_events == len(event_ids)
                    and outbox_total > 0
                    and outbox_terminal == outbox_total
                )
                if terminal_events == len(event_ids) and not pipeline_elapsed:
                    pipeline_elapsed = time.perf_counter() - benchmark_started
                if complete:
                    break
                if time.monotonic() >= deadline:
                    break
                time.sleep(0.25)

            cursor.execute(
                """
                SELECT status, attempt_count, kind, dedupe_key
                FROM outbox_messages
                WHERE event_id = ANY(%s)
                """,
                (event_ids,),
            )
            outbox_rows = cursor.fetchall()
            cursor.execute(
                """
                SELECT prior_outbox_attempts
                FROM event_redrives
                WHERE event_id = ANY(%s)
                """,
                (event_ids,),
            )
            prior_outbox_attempts = [
                row[0] for row in cursor.fetchall()
            ]

            cursor.execute(
                """
                SELECT extract(epoch FROM (processed_at - timestamp)) * 1000
                FROM events
                WHERE id = ANY(%s)
                  AND processing_status = 'PROCESSED'
                  AND processed_at IS NOT NULL
                """,
                (event_ids,),
            )
            event_latencies = [float(row[0]) for row in cursor.fetchall()]

            cursor.execute(
                """
                SELECT extract(epoch FROM (dispatched_at - created_at)) * 1000
                FROM outbox_messages
                WHERE event_id = ANY(%s)
                  AND dispatched_at IS NOT NULL
                """,
                (event_ids,),
            )
            outbox_latencies = [float(row[0]) for row in cursor.fetchall()]

    if not pipeline_elapsed:
        pipeline_elapsed = time.perf_counter() - benchmark_started
    return {
        "persisted": summarize_persisted_state(
            event_rows,
            outbox_rows,
            prior_outbox_attempts,
        ),
        "event_latencies": event_latencies,
        "outbox_latencies": outbox_latencies,
        "missing_events": max(len(event_ids) - len(event_rows), 0),
        "pipeline_elapsed": pipeline_elapsed,
        "timed_out": not complete,
    }


def report_percentiles(label, values):
    if not values:
        print(f"{label}: no samples")
        return
    for name, quantile in (("p50", 0.50), ("p95", 0.95), ("p99", 0.99)):
        print(f"{label} {name}: {percentile(values, quantile):.2f} ms")


async def main():
    run_id = uuid.uuid4().hex[:12]
    semaphore = asyncio.Semaphore(CONCURRENCY)
    async with httpx.AsyncClient(timeout=30) as client:
        token = await login(client)
        benchmark_started = time.perf_counter()
        results = await asyncio.gather(
            *(
                submit_event(client, token, semaphore, run_id, number)
                for number in range(ITERATIONS)
            )
        )
        acceptance_elapsed = time.perf_counter() - benchmark_started

    submission = summarize_submissions(results)
    event_ids = submission["event_ids"]
    print(f"Total events submitted: {submission['submitted']}")
    print(
        "HTTP acceptance: "
        f"{submission['accepted']} succeeded, {submission['failed']} failed"
    )
    if acceptance_elapsed:
        print(
            "HTTP acceptance throughput: "
            f"{submission['accepted'] / acceptance_elapsed:.2f} events/s"
        )
    else:
        print("HTTP acceptance throughput: not measurable (zero elapsed time)")
    report_percentiles(
        "HTTP acceptance latency",
        submission["acceptance_latencies"],
    )

    database_url = os.getenv("LIGHTHOUSE_BENCHMARK_DATABASE_URL")
    if not database_url:
        print(
            "Persisted event outcomes, retry/failure rates, and background "
            "latency were not measured; set "
            "LIGHTHOUSE_BENCHMARK_DATABASE_URL to the same test instance."
        )
        return
    if not event_ids:
        print(
            "Persisted event outcomes, retry/failure rates, and background "
            "latency are N/A because no accepted event IDs were returned."
        )
        return

    measurement = await asyncio.to_thread(
        wait_for_pipeline_completion,
        event_ids,
        COMPLETION_TIMEOUT,
        benchmark_started,
    )
    persisted = measurement["persisted"]
    print(
        "Persisted event states at end of measurement window: "
        f"PROCESSED={persisted['events_processed']}, "
        f"FAILED={persisted['events_failed']}, "
        f"DEAD_LETTER={persisted['events_dead_lettered']}, "
        f"PENDING_OR_PROCESSING={persisted['events_pending_or_processing']}"
    )
    outbox_states = persisted["outbox_state_counts"]
    print(
        "Persisted outbox states at end of measurement window: "
        f"PENDING={outbox_states['PENDING']}, "
        f"PROCESSING={outbox_states['PROCESSING']}, "
        f"DISPATCHED={outbox_states['DISPATCHED']}, "
        f"DEAD_LETTER={persisted['outbox_dead_lettered']}"
    )
    if measurement["missing_events"]:
        print(
            "Accepted event IDs missing from the benchmark database: "
            f"{measurement['missing_events']}"
        )
    print(
        "Measurement completion: "
        f"{'TIMED OUT' if measurement['timed_out'] else 'complete'} "
        f"(completion wait limit: {COMPLETION_TIMEOUT:.1f}s)"
    )
    print(
        "Total persisted retry attempts: "
        f"{persisted['total_retries']} "
        f"(event processing={persisted['event_retries']}, "
        f"outbox dispatch={persisted['outbox_retries']})"
    )
    retry_rate = persisted["retry_rate"]
    if retry_rate is None:
        print("Retry rate: N/A (no persisted processing or outbox attempts)")
    else:
        print(
            "Retry rate: "
            f"{retry_rate * 100:.2f}% "
            f"({persisted['total_retries']} retries / "
            f"{persisted['total_attempts']} total event-processing plus "
            "outbox-dispatch attempts)"
        )
    failure_rate = persisted["processing_failure_rate"]
    if failure_rate is None:
        print(
            "Processing failure rate: N/A "
            "(no event-processing attempts with known outcomes)"
        )
    else:
        print(
            "Processing failure rate: "
            f"{failure_rate * 100:.2f}% "
            f"({persisted['failed_processing_attempts']} failed / "
            f"{persisted['resolved_processing_attempts']} completed "
            "event-processing attempts; active attempts are excluded)"
        )
    if measurement["pipeline_elapsed"]:
        print(
            "Successful processing throughput: "
            f"{persisted['events_processed'] / measurement['pipeline_elapsed']:.2f} "
            "events/s"
        )
    else:
        print("Successful processing throughput: not measurable")
    report_percentiles(
        "Ingestion-to-processing latency",
        measurement["event_latencies"],
    )
    report_percentiles(
        "Outbox creation-to-dispatch latency",
        measurement["outbox_latencies"],
    )


if __name__ == "__main__":
    asyncio.run(main())
