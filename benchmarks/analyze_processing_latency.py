import argparse
import math
import re
import statistics
from pathlib import Path


PROCESSING_PATTERNS = (
    re.compile(r"processing=([\d.]+)ms"),
    re.compile(r"processing_ms=([\d.]+)"),
)


def parse_args():
    parser = argparse.ArgumentParser(
        description=(
            "Summarize processing durations from archived worker logs. "
            "Accepts processing=12.3ms and current processing_ms=12.3 fields."
        )
    )
    parser.add_argument(
        "log_file",
        type=Path,
        help="Path to a worker log file; durations are interpreted as milliseconds.",
    )
    return parser.parse_args()


def main():
    args = parse_args()
    if not args.log_file.is_file():
        raise SystemExit(
            "Input log file does not exist or is not a file: "
            f"{args.log_file}"
        )

    try:
        text = args.log_file.read_text(encoding="utf-8")
    except OSError as exc:
        raise SystemExit(f"Could not read input log file: {exc}") from exc

    matches = [
        match
        for pattern in PROCESSING_PATTERNS
        for match in pattern.findall(text)
    ]
    latencies = []
    for value in matches:
        latency = float(value)
        if math.isfinite(latency) and latency >= 0:
            latencies.append(latency)
    if not latencies:
        raise SystemExit(
            "No processing duration fields found. Expected "
            "'processing=12.3ms' or 'processing_ms=12.3'."
        )

    latencies.sort()
    count = len(latencies)
    p95 = latencies[math.ceil(0.95 * count) - 1]
    print(f"Samples: {count}")
    print(f"Average: {statistics.mean(latencies):.2f} ms")
    print(f"Median: {statistics.median(latencies):.2f} ms")
    print(f"Min: {latencies[0]:.2f} ms")
    print(f"Max: {latencies[-1]:.2f} ms")
    print(f"P95: {p95:.2f} ms")


if __name__ == "__main__":
    main()