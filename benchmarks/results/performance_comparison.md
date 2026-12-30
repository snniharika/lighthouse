# Stage 4 and Stage 5 performance evidence

These are three distinct observations, not a controlled before/after
experiment. The Stage 4 result is preserved as the historical baseline. The
Stage 5 100-event profile and final Stage 5 workloads must not be conflated.

## Recorded profiles

| Profile | Events / workload | Request and worker configuration | Acceptance throughput | Processing throughput | Acceptance P95 | Processing P95 | Outbox P95 |
|---|---|---|---:|---:|---:|---:|---:|
| Stage 4 baseline | 50-event benchmark | HTTP concurrency 5; worker configuration not retained here | 63.03 events/s | 10.86 events/s | 162.40 ms | 3714.42 ms | 4112.87 ms |
| Initial Stage 5 profile | 100-event benchmark | Solo Celery worker; request concurrency not retained | 133.64 events/s | 11.02 events/s | 60.51 ms | 8064.12 ms | 9849.27 ms |
| Final Stage 5 burst | 10,000-event finite burst | HTTP concurrency 20; solo worker; batch 100; dispatch concurrency 8 | 166.75 events/s | 44.06 events/s | 167.20 ms | 158.57 s | 159.36 s |
| Final Stage 5 sustained | 50 events/s for 180 s, 9,000 events | Scheduled 50/s; solo worker; batch 100; dispatch concurrency 8 | 50.00 events/s | 35.81 events/s | 12.87 ms | 69.59 s | 64.03 s |

Processing and outbox percentiles are persistent end-to-end/queueing latency
measurements, not the duration of a single function invocation. The sustained
profile's offered load and measured acceptance rate both equal 50 events/s.

## Why these are not directly comparable

The Stage 4 baseline used 50 events and HTTP concurrency 5. The initial Stage 5
profile used 100 events and a solo worker, but its request concurrency was not
retained. The final Stage 5 burst used 10,000 events and concurrency 20; the
sustained test offered 50 requests/s over three minutes. Finite-burst and
fixed-rate sustained workloads exercise queueing differently.

The records do not establish matched host resource limits, identical service
state, or complete commands and raw samples for every earlier profile. Although
the benchmark separates HTTP acceptance from persisted processing and outbox
latency, differences in workload/configuration are enough to preclude
attributing the observed differences to Stage 5 code changes. No percentage
improvement is claimed.

For future comparisons, retain the exact invocation and environment, use the
same event count or arrival-rate schedule, request concurrency, worker count
and pool, service versions and resource limits, benchmark database state, and
latency/throughput definitions. Run repeated trials and retain raw results.

## Detailed reports

- [Stage 4 baseline](stage4_baseline.md)
- [Stage 5 10,000-event burst](stage5_burst_10000.md)
- [Stage 5 sustained load](stage5_sustained_load.md)
