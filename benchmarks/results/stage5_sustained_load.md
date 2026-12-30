# Stage 5 sustained-load benchmark

## Recorded results

The workload offered 50 events per second for 180 seconds, for 9,000 submitted
events.

| Measure | Result |
|---|---:|
| Events submitted / HTTP accepted / HTTP failures | 9,000 / 9,000 / 0 |
| Events processed / failed / dead-lettered / pending at completion | 9,000 / 0 / 0 / 0 |
| Outbox dispatched / pending / processing / dead-lettered | 27,000 / 0 / 0 / 0 |
| Offered load | 50 events/s for 180 s |
| Measured HTTP acceptance throughput | 50.00 events/s |
| Successful processing throughput | 35.81 events/s |
| HTTP acceptance P50 / P95 / P99 | 8.23 / 12.87 / 16.80 ms |
| Ingestion-to-processing P50 / P95 / P99 | 43.72 / 69.59 / 70.87 s |
| Outbox creation-to-dispatch P50 / P95 / P99 | 37.21 / 64.03 / 65.98 s |
| Persisted retries | 0 |
| Retry rate | 0 / 36,000 event-processing plus outbox-dispatch attempts |
| Processing failure rate | 0 / 9,000 completed processing attempts |
| Time from first ingestion until all events processed | 251.26 s |
| Time from first ingestion until the entire outbox dispatched | 270.15 s |

The outbox count is three dispatched side-effect messages per event in this
run.

## Configuration and methodology

- Outbox batch size: 100 (the selected application default).
- Outbox dispatch concurrency: 8.
- Celery worker: solo pool, one worker process.
- HTTP offered rate: 50 requests/s, scheduled every 20 ms, for 180 seconds.
- Services: disposable PostgreSQL 16, Redis 7, and Elasticsearch 8.12.0.
- Acceptance throughput and latency are based on the HTTP requests.
- Processing throughput is successful events divided by elapsed benchmark time
  until all events reached a terminal state.
- Processing latency uses persisted `processed_at - timestamp`; outbox latency
  uses persisted `dispatched_at - created_at`. Percentiles use the benchmark's
  nearest-rank calculation.
- Backlog time series was sampled approximately every five seconds during the
  workload. Additional backlog points were reconstructed from persisted event
  and outbox timestamps.
- Retry counts and event states come from persisted database records.

## Backlog behavior

The event and outbox backlogs grew during the 180-second arrival window; no
steady backlog plateau was observed. The sampled/reconstructed high-water
points were approximately 2,882 events pending/processing and 6,938 outbox
messages pending/processing around the end of ingestion. After ingestion
stopped, the event backlog drained first. The full outbox drained 270.15
seconds after the first event arrived, about 90 seconds after the offered-load
period ended.

## Resource samples

Samples were collected approximately every five seconds. API and worker CPU
were sampled from process CPU ticks; container CPU and memory came from Docker
statistics. CPU is expressed as a percentage of one core. Memory is maximum
sampled RSS/container usage.

| Service | CPU average / maximum | Maximum sampled memory |
|---|---:|---:|
| API | 18.5% / 37.5% | 104.8 MiB |
| Celery worker | 72.8% / 94.8% | 89.9 MiB |
| PostgreSQL | 50.8% / 82.2% | 130.6 MiB |
| Redis | 1.8% / 2.9% | 17.1 MiB |
| Elasticsearch | 4.4% / 83.5% | 1,193.0 MiB |

PostgreSQL active connections ranged from 1 to 6; this includes the sampler
connection/query. Sampling can miss short-lived resource peaks. The disposable
database contained completed benchmark data from prior runs; event, backlog,
and latency measurements were filtered to this run's user, but resource
measurements cover the shared service processes.

## Interpretation and limitations

At this offered rate, backlog grew because the single worker's measured
successful processing throughput was below the arrival rate. The worker did
drain the backlog after ingestion stopped. This result is specific to the
single-worker disposable setup and does not establish capacity with other
worker counts, host resources, or deployment settings.
