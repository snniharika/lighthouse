# Stage 5 burst benchmark: 10,000 events

## Recorded results

| Measure | Result |
|---|---:|
| Events submitted / HTTP accepted / HTTP failures | 10,000 / 10,000 / 0 |
| Events processed / failed / dead-lettered / pending at completion | 10,000 / 0 / 0 / 0 |
| Outbox dispatched / pending / processing / dead-lettered | 30,000 / 0 / 0 / 0 |
| HTTP acceptance throughput | 166.75 events/s |
| Successful processing throughput | 44.06 events/s |
| HTTP acceptance P50 / P95 / P99 | 118.68 / 167.20 / 204.13 ms |
| Ingestion-to-processing P50 / P95 / P99 | 83.37 / 158.57 / 165.34 s |
| Outbox creation-to-dispatch P50 / P95 / P99 | 96.20 / 159.36 / 164.91 s |
| Persisted retries | 0 |
| Retry rate | 0 / 40,000 event-processing plus outbox-dispatch attempts |
| Processing failure rate | 0 / 10,000 completed processing attempts |

All submitted events were accepted and the benchmark reached a complete
measurement before its 900-second completion limit. The outbox count represents
three dispatched side-effect messages per event in this run.

## Configuration and methodology

- Outbox batch size: 100 (the selected application default).
- Outbox dispatch concurrency: 8.
- Celery worker: solo pool, one worker process.
- HTTP request concurrency: 20.
- Services: disposable PostgreSQL 16, Redis 7, and Elasticsearch 8.12.0.
- Acceptance throughput and latency are computed from the HTTP submission
  interval and accepted request samples.
- Processing throughput is successful events divided by elapsed benchmark time
  until every submitted event reached a terminal state.
- Processing latency uses persisted `processed_at - timestamp`; outbox latency
  uses persisted `dispatched_at - created_at`. Percentiles use the benchmark's
  nearest-rank calculation.
- Retry counts and event states come from persisted database records, not HTTP
  status codes.

## Resource samples

Samples were collected approximately every five seconds. API and worker CPU
were sampled from process CPU ticks; container CPU and memory came from Docker
statistics. CPU is expressed as a percentage of one core. Memory is the maximum
sampled RSS/container usage.

| Service | CPU average / maximum | Maximum sampled memory |
|---|---:|---:|
| API | 16.9% / 83.2% | 109.3 MiB |
| Celery worker | 71.2% / 86.7% | 89.9 MiB |
| PostgreSQL | 47.3% / 96.0% | 107.7 MiB |
| Redis | 1.7% / 3.2% | 10.6 MiB |
| Elasticsearch | 9.5% / 58.7% | 1,123.3 MiB |

PostgreSQL active connections ranged from 1 to 3; this includes the sampler
connection/query. These periodic samples can miss short-lived peaks. Host
hardware/resource limits and raw per-sample metrics were not retained.

## Interpretation and limitations

This was a finite burst at a request concurrency of 20, not a sustained-rate
test. The high ingestion-to-processing and outbox latencies indicate queueing
under the offered burst. The run does not establish a sustainable ingestion
rate or a performance improvement over the Stage 4 baseline; workloads and
configurations differ.
