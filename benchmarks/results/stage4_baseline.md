# Stage 4 benchmark baseline

This is the historical Stage 4 reference. It is retained as recorded and is not
replaced by later Stage 5 profiles.

## Recorded results

| Measure | Result |
|---|---:|
| Events submitted | 50 |
| HTTP acceptance throughput | 63.03 events/s |
| Successful processing throughput | 10.86 events/s |
| HTTP acceptance P95 | 162.40 ms |
| Ingestion-to-processing P95 | 3714.42 ms |
| Outbox creation-to-dispatch P95 | 4112.87 ms |

## Method and limitations

The Stage 4 pipeline benchmark measured HTTP acceptance separately from
background event completion and outbox dispatch. Request concurrency was 5.
The throughput and latency values above are the recorded benchmark results.

The historical record does not retain the exact service resource limits,
complete invocation, per-request raw samples, or P50/P99 values. This reference
must not be treated as a controlled comparison with the later 100-event Stage 5
profile or the 10,000-event and sustained Stage 5 workloads.
