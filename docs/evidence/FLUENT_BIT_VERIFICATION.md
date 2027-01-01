# Fluent Bit Integration — End-to-End Verification

**Project:** Lighthouse  
**Integration:** Fluent Bit Linux Authentication Log Ingestion  
**Verification date:** December 31, 2026  
**Status:** Successfully verified

## 1. Objective

Integrate Fluent Bit with Lighthouse to collect real Linux SSH authentication events from the systemd journal and forward normalized security events to the Lighthouse backend.

## 2. Architecture

1. OpenSSH generates authentication-related journal entries.
2. Fluent Bit reads SSH service logs from systemd journal.
3. A Lua filter identifies and normalizes recognized SSH authentication events.
4. Fluent Bit forwards normalized JSON events to Lighthouse through the event ingestion API.
5. Lighthouse authenticates the collector using a dedicated ingestion token.
6. The backend processes and stores the event through its existing event-processing pipeline.
7. The event becomes visible in the Lighthouse Events interface.

## 3. Verified Test Case

**Test:** Invalid SSH user authentication attempt against the local SSH service.

**Generated event:**
- Event type: `ssh_invalid_user`
- Source: `127.0.0.1`
- Severity: HIGH
- Message: `ssh_invalid_user`

**Lighthouse result:**
- Event ID: `10046`
- Successfully displayed in the Events interface.
- Screenshot: `fluent-bit-ssh-ingestion.png`

## 4. Verification Results

| Component | Result |
|---|---|
| OpenSSH service | Verified |
| SSH journal event generation | Verified |
| Fluent Bit systemd journal input | Verified |
| Lua event normalization | Verified through successful ingestion |
| Collector token authentication | Verified after correcting token mismatch |
| Lighthouse ingestion API connectivity | Verified |
| Backend event ingestion | Verified |
| Frontend event visibility | Verified |

## 5. Authentication Configuration

- Dedicated Lighthouse collector account configured.
- Collector ingestion token configured in the API environment.
- Matching token configured in `/etc/fluent-bit/lighthouse.env`.
- Token comparison verified locally.
- Token values are intentionally excluded from this record.

## 6. Implementation Notes

- Fluent Bit runs as a dedicated Linux service account.
- Journal access is provided through the `systemd-journal` group.
- Fluent Bit uses filesystem buffering.
- SSH logs are normalized into Lighthouse event fields.
- The existing Lighthouse event ingestion and processing pipeline is reused.

## 7. Evidence

See `fluent-bit-ssh-ingestion.png` for the successfully ingested event displayed in Lighthouse.

## 8. Limitations

This verification establishes successful ingestion of a local SSH authentication event. It does not establish production-scale ingestion, lossless delivery under all failure conditions, or remote-host ingestion.