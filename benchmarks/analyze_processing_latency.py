import re
import statistics
from pathlib import Path

log_file = Path("benchmarks/processing_latency.log")

text = log_file.read_text()

matches = re.findall(r"processing=([\d.]+)ms", text)

latencies = [float(x) for x in matches]

if not latencies:
    print("No latency values found.")
    exit()

latencies.sort()

count = len(latencies)
average = statistics.mean(latencies)
median = statistics.median(latencies)
minimum = min(latencies)
maximum = max(latencies)

index_95 = int(count * 0.95)
p95 = latencies[index_95]

print("=" * 50)
print(f"Samples : {count}")
print(f"Average : {average:.2f} ms")
print(f"Median  : {median:.2f} ms")
print(f"Min     : {minimum:.2f} ms")
print(f"Max     : {maximum:.2f} ms")
print(f"P95     : {p95:.2f} ms")
print("=" * 50)