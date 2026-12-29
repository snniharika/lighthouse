# Lighthouse

**Lighthouse** is a real-time security monitoring platform that ingests security events, detects suspicious activity using rule-based threat detection, and surfaces alerts through a fully asynchronous, production-style backend architecture.

Built with **FastAPI**, **PostgreSQL**, **Redis**, **Celery**, **Elasticsearch**, and **Prometheus/Grafana**. Lighthouse mirrors the kind of stack used in real SOC tooling, combining transactional storage, asynchronous processing, real-time streaming, search, and observability into one system.

> 📄 For a deep dive into system design, data flow, and design decisions, see [`ARCHITECTURE.md`](app/docs/ARCHITECTURE.md).

---

## Features

- **JWT-based authentication** — user registration and login with bcrypt password hashing
- **Event ingestion API** — authenticated users can submit security events (source, severity, message, timestamp)
- **Filtering & pagination** on all event queries to handle high-volume log data
- **Real-time streaming** of events and alerts to clients via WebSockets + Redis Pub/Sub
- **Automated threat detection** — async Celery workers run rule-based detection (brute force, suspicious auth behavior, API abuse) on every ingested event
- **Alert management** — auto-generated alerts stored in PostgreSQL with dedicated retrieval and stats endpoints
- **Scheduled background jobs** via Celery Beat (e.g. periodic alert summaries) and worker monitoring via Flower
- **Full-text search & dashboards** — events indexed into Elasticsearch, visualized in Kibana
- **Application observability** — Prometheus API and worker metrics, with a provisioned Grafana event-pipeline dashboard
- **Fully containerized** — one-command spin-up of the entire stack via Docker Compose

---

## Tech Stack

| Layer | Technology |
|---|---|
| API Framework | FastAPI |
| Database | PostgreSQL, SQLAlchemy, Alembic |
| Async Task Queue | Celery, Celery Beat, Flower |
| Messaging / Caching | Redis (Pub/Sub + Celery broker) |
| Real-time | WebSockets |
| Search & Analytics | Elasticsearch, Kibana |
| Monitoring | Prometheus, Grafana |
| Auth | JWT |
| Infrastructure | Docker, Docker Compose |

---

## High-Level Architecture

```
Client → FastAPI
          └──► PostgreSQL transaction (event + processing outbox row)
                         │
                         ▼
             Celery Beat outbox dispatcher → Redis/Celery
                                               │
                                               ▼
                                  Worker claims event under a DB lease
                                  ├──► Detection rules + alerts (transaction)
                                  └──► Side-effect outbox records
                                         ├──► Elasticsearch → Kibana
                                         └──► User-scoped Redis Pub/Sub → WebSockets
```

Full data flow, table design, and rationale behind each architectural decision are documented in [`ARCHITECTURE.md`](app/docs/ARCHITECTURE.md).

The database outbox is the durable source for task dispatch and post-processing effects. Event processing and outbox claims use PostgreSQL row locks and leases; external effects are retried with bounded exponential backoff. Elasticsearch writes use the event ID as the document ID. Redis Pub/Sub delivery is at-least-once, so a dispatcher crash after publishing but before recording completion can produce a duplicate message; event and alert payload IDs are stable for consumer-side deduplication.

The Stage 3 migration marks pre-existing events as processed rather than replaying them, avoiding duplicate alerts when legacy processing had already completed. Whether a legacy event's prior side effects completed cannot be reconstructed, so historical events are not automatically re-indexed or re-published.

### Event pipeline retry settings

These optional positive-integer environment variables can be set in the runtime environment (the application defaults are shown):

| Variable | Default | Purpose |
|---|---:|---|
| `EVENT_MAX_ATTEMPTS` | `5` | Maximum event processing attempts |
| `EVENT_RETRY_BASE_SECONDS` | `5` | Initial event retry delay |
| `EVENT_RETRY_MAX_SECONDS` | `300` | Maximum event backoff delay |
| `EVENT_PROCESSING_LEASE_SECONDS` | `300` | Event processing lease duration |
| `OUTBOX_MAX_ATTEMPTS` | `10` | Maximum outbox delivery attempts |
| `OUTBOX_RETRY_BASE_SECONDS` | `5` | Initial outbox retry delay |
| `OUTBOX_RETRY_MAX_SECONDS` | `300` | Maximum outbox backoff delay |
| `OUTBOX_LEASE_SECONDS` | `120` | Outbox claim lease duration |
| `OUTBOX_NETWORK_TIMEOUT_SECONDS` | `30` | Maximum duration of an individual outbox network operation |
| `OUTBOX_BATCH_SIZE` | `100` | Maximum messages dispatched per dispatcher run |
| `OUTBOX_DISPATCH_CONCURRENCY` | `8` | Maximum independent outbox side effects dispatched concurrently |
| `RECOVERY_BATCH_SIZE` | `100` | Maximum stale records recovered per run |

---

## Project Structure

```
lighthouse/
├── app/                  # Application source (API, models, services, detection engine)
├── alembic/              # Database migrations
├── benchmarks/           # Performance/load testing scripts
├── Dockerfile
├── docker-compose.yml    # Full stack: API, workers, Postgres, Redis, ES, Kibana, Prometheus, Grafana
├── prometheus.yml        # Prometheus scrape configuration
├── alembic.ini
├── requirements.txt
└── ARCHITECTURE.md
```

---

## Getting Started

### Prerequisites

- [Docker](https://docs.docker.com/get-docker/) & Docker Compose
- Python 3.10+ (only needed for running things outside Docker, e.g. Alembic locally)

### 1. Clone the repository

```bash
git clone https://github.com/snniharika/lighthouse.git
cd lighthouse
```

### 2. Configure environment variables

Copy the example environment file to create your local `.env` file:

```bash
cp .env.example .env
```

Never commit `.env` to Git (it is already listed in `.gitignore`). Update the placeholder values in `.env`:

- Set `POSTGRES_USER`, `POSTGRES_PASSWORD`, and `POSTGRES_DB`, and keep `DATABASE_URL` consistent with them. Use `db` as the hostname and port `5432` for Docker Compose container-to-container communication.
- Generate a strong `JWT_SECRET_KEY` (at least 32 bytes, with no leading or trailing whitespace):

```bash
python3 -c "import secrets; print(secrets.token_urlsafe(48))"
```

Example `.env` structure (see [`.env.example`](./.env.example)):

```env
POSTGRES_USER=lighthouse_example_user
POSTGRES_PASSWORD=replace-with-strong-postgres-password
POSTGRES_DB=lighthouse
DATABASE_URL=postgresql://lighthouse_example_user:replace-with-strong-postgres-password@db:5432/lighthouse

REDIS_URL=redis://redis:6379/0
ELASTICSEARCH_URL=http://elasticsearch:9200

JWT_SECRET_KEY=replace-me-generate-with-secrets-module
JWT_ALGORITHM=HS256
ACCESS_TOKEN_EXPIRE_MINUTES=30
```

- `JWT_ALGORITHM` must be one of `HS256`, `HS384`, or `HS512`.
- `ACCESS_TOKEN_EXPIRE_MINUTES` must be an integer between `1` and `1440`.
- The placeholder `JWT_SECRET_KEY` value above is intentionally rejected at startup.

### 3. Start the stack

```bash
docker-compose up --build
```

This spins up:

- **FastAPI** app server
- **PostgreSQL** database
- **Redis**
- **Celery worker** + **Celery Beat** + **Flower**
- **Elasticsearch** + **Kibana**
- **Prometheus** + **Grafana**

### 4. Run database migrations

```bash
docker-compose exec api alembic upgrade head
```

### 5. Access the services

| Service | URL |
|---|---|
| API docs (Swagger) | http://localhost:8000/docs |
| Flower (Celery monitoring) | http://localhost:5555 |
| Kibana | http://localhost:5601 |
| Grafana | http://localhost:3000 |
| Prometheus | http://localhost:9090 |

---

## API Overview

| Method | Endpoint | Description |
|---|---|---|
| POST | `/auth/register` | Register a new user |
| POST | `/auth/login` | Authenticate and receive a JWT |
| POST | `/events/ingest` | Ingest a new security event |
| GET | `/events` | List events (filter by severity, source, time range; paginated) |
| GET | `/events/search` | Full-text search over indexed events (Elasticsearch) |
| GET | `/events/{event_id}` | Retrieve a single event |
| GET | `/alerts` | List generated alerts |
| GET | `/alerts/stats` | Alert statistics summary |
| GET | `/alerts/{alert_id}` | Retrieve a single alert |
| PATCH | `/alerts/{alert_id}/resolve` | Mark an alert as resolved |
| WS | `/ws/stream` | Real-time event stream |
| WS | `/ws/alerts` | Real-time alert stream |
| GET | `/health/redis` | Redis connectivity check |
| GET | `/health/ready` | PostgreSQL, Redis and Elasticsearch readiness |
| GET | `/metrics` | HTTP and event-pipeline Prometheus metrics |
| GET | `/admin/dead-letters` | Administrator-only dead-letter inspection |
| POST | `/admin/dead-letters/events/{event_id}/redrive` | Administrator-only event redrive |
| POST | `/admin/dead-letters/outbox/{outbox_id}/redrive` | Administrator-only outbox redrive |

Full interactive documentation (Swagger UI) is available at `/docs` once the app is running.

---

## Performance and Benchmarking

The recorded runs are workload-specific, not a controlled before/after
comparison. The final Stage 5 burst accepted 10,000 events at 166.75 events/s
(acceptance P95 167.20 ms) and processed them at 44.06 events/s (processing
P95 158.57 s; outbox P95 159.36 s). At a sustained offered load of 50 events/s,
the single-worker setup accepted and processed 9,000 events, but backlog grew
during ingestion and drained only after the load stopped. These results do not
show that one worker can sustain 50 events/s without backlog growth.

| Profile | Acceptance throughput | Processing throughput | Acceptance P95 | Processing P95 | Outbox P95 |
|---|---:|---:|---:|---:|---:|
| Stage 4 baseline (50 events) | 63.03 events/s | 10.86 events/s | 162.40 ms | 3.71 s | 4.11 s |
| Stage 5 initial profile (100 events) | 133.64 events/s | 11.02 events/s | 60.51 ms | 8.06 s | 9.85 s |
| Stage 5 final burst (10,000 events) | 166.75 events/s | 44.06 events/s | 167.20 ms | 158.57 s | 159.36 s |
| Stage 5 sustained (50 events/s, 180 s) | 50.00 events/s | 35.81 events/s | 12.87 ms | 69.59 s | 64.03 s |

The workloads differ in size, arrival pattern, and/or retained configuration;
the Stage 5 initial profile's request concurrency is unknown. Do not interpret
the table as a causal performance comparison. Detailed methodology, resource
samples, and limitations are in the [Stage 4 baseline](benchmarks/results/stage4_baseline.md),
[Stage 5 burst](benchmarks/results/stage5_burst_10000.md),
[Stage 5 sustained-load](benchmarks/results/stage5_sustained_load.md), and
[comparison notes](benchmarks/results/performance_comparison.md).

Run the existing scripts against a live **disposable/test** instance. Both
scripts require `LIGHTHOUSE_BENCHMARK_USERNAME` and
`LIGHTHOUSE_BENCHMARK_PASSWORD`; set `LIGHTHOUSE_BENCHMARK_URL` if the API is
not at `http://localhost:8000`. The pipeline benchmark also requires
`LIGHTHOUSE_BENCHMARK_DATABASE_URL` pointing to the same disposable database
used by the API to measure persisted processing/outbox results.

```bash
export LIGHTHOUSE_BENCHMARK_URL=http://localhost:8000
export LIGHTHOUSE_BENCHMARK_USERNAME=benchmark-user
export LIGHTHOUSE_BENCHMARK_PASSWORD='use-a-test-account-password'
export LIGHTHOUSE_BENCHMARK_DATABASE_URL='postgresql://user:password@localhost:5433/test_db'

# HTTP acceptance only; defaults to 10,000 requests and concurrency 5.
.venv/bin/python benchmarks/benchmark_ingest.py

# HTTP acceptance plus persisted background results; defaults to 100 events,
# concurrency 5, and a 60-second completion wait.
LIGHTHOUSE_BENCHMARK_EVENTS=10000 \
LIGHTHOUSE_BENCHMARK_CONCURRENCY=20 \
LIGHTHOUSE_BENCHMARK_COMPLETION_TIMEOUT=900 \
.venv/bin/python benchmarks/benchmark_pipeline.py
```

`benchmark_ingest.py` reports request acceptance only. `benchmark_pipeline.py`
separates HTTP acceptance from event processing and outbox dispatch using
persisted database state; it does not measure WebSocket delivery or alert
completion. Use disposable infrastructure, not an application/production
database. The Stage 5 sustained result used one solo Celery worker: it drained
the backlog after ingestion ceased, but did not keep backlog flat at the
offered 50 events/s.

Prometheus scrapes API metrics at `/metrics` and the Celery worker's internal `/metrics` endpoint on port `8001`. The worker endpoint is container-network-only. Grafana provisions its Prometheus datasource and the **Lighthouse Event Pipeline** dashboard from `grafana/provisioning/` and `grafana/dashboards/` at startup. Pipeline metric labels use only bounded state or pipeline names and contain no user or event identifiers.

## Operations

### Dead-letter inspection and redrive

Only users with `users.is_admin = true` can access `/admin/dead-letters`. New accounts are non-administrative. Provision administrator status through a trusted database operator process, never through an end-user endpoint; for example, after verifying the intended account:

```sql
UPDATE users SET is_admin = TRUE WHERE username = 'operator-account';
```

The inspection response includes event/outbox identifiers, state, attempt counts, and sanitized failure text; it omits event payloads and tenant identifiers. Redrive is transactional and allowed only from a dead-letter state. It records the operator and previous attempt counts in `event_redrives`, then requeues the event or the selected side effect. A repeated request conflicts after the first redrive. Event processing remains idempotent and side effects remain at-least-once.

### Database backup and migrations

Before deploying a migration, take a database backup and verify a restore using a disposable database. For a local Compose deployment:

```bash
docker compose exec -T db sh -c 'pg_dump -U "$POSTGRES_USER" "$POSTGRES_DB"' > lighthouse-backup.sql
docker compose exec api alembic upgrade head
```

Restore into an empty disposable or replacement database and verify application startup before directing traffic to it:

```bash
docker compose exec -T db sh -c 'psql -v ON_ERROR_STOP=1 -U "$POSTGRES_USER" "$POSTGRES_DB"' < lighthouse-backup.sql
```

Do not treat `alembic downgrade -1` as a data-preserving rollback: the Stage 5 downgrade removes the redrive audit table and cumulative attempt column. Export that audit data and assess writes made since deployment before considering downgrade or backup restoration. Backup/restore procedures have not been validated against production data.

### Dependency recovery and shutdown

`/health/ready` reports only dependency health states (PostgreSQL, Redis, Elasticsearch) and returns HTTP 503 unless all are reachable. Outbox retries recover temporary Redis, broker and Elasticsearch failures; Elasticsearch indexing uses stable event IDs, while Redis Pub/Sub remains at-least-once. Celery workers use a prefetch multiplier of one and Compose grants workers a five-minute graceful-stop window; lease recovery remains the fallback after an unclean worker exit. Monitor pending/processing backlog, retries, dead letters, and dependency failure metrics in Grafana.

---

## License

This project is licensed under the MIT License. See the [LICENSE](./LICENSE) file for details.
