import re
import statistics
import subprocess

pattern = re.compile(r"end_to_end=([0-9.]+)ms")

logs = subprocess.check_output(
    [
        "docker",
        "compose",
        "logs",
        "celery_worker",
    ],
    text=True,
)

latencies = []

for line in logs.splitlines():

    match = pattern.search(line)

    if match:
        latencies.append(float(match.group(1)))

if not latencies:
    print("No end-to-end latency found.")
    exit()

latencies = [
    x
    for x in latencies
    if x < 1000
]

latencies.sort()

print()
print("=" * 60)

print(f"Samples : {len(latencies)}")
print(f"Average : {statistics.mean(latencies):.2f} ms")
print(f"Median  : {statistics.median(latencies):.2f} ms")
print(f"Min     : {min(latencies):.2f} ms")
print(f"Max     : {max(latencies):.2f} ms")
print(f"P95     : {latencies[int(len(latencies) * 0.95)]:.2f} ms")

print("=" * 60)