# Lighthouse

**Lighthouse** is a real-time security monitoring platform that ingests security events, detects suspicious activity using rule-based threat detection, and surfaces alerts through a fully asynchronous, production-style backend architecture.

Built with **FastAPI**, **PostgreSQL**, **Redis**, **Celery**, **Elasticsearch**, and **Prometheus/Grafana**. Lighthouse mirrors the kind of stack used in real SOC tooling, combining transactional storage, asynchronous processing, real-time streaming, search, and observability into one system.

> 📄 For a deep dive into system design, data flow, and design decisions, see [`ARCHITECTURE.md`](./ARCHITECTURE.md).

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

Full data flow, table design, and rationale behind each architectural decision are documented in [`ARCHITECTURE.md`](./ARCHITECTURE.md).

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
| `OUTBOX_BATCH_SIZE` | `100` | Maximum messages claimed per dispatcher run |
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
| GET | `/metrics` | HTTP and event-pipeline Prometheus metrics |

Full interactive documentation (Swagger UI) is available at `/docs` once the app is running.

---

## Benchmarks

The `benchmarks/` directory contains reproducible live-instance workloads:

- `benchmark_ingest.py` measures HTTP acceptance throughput and request latency.
- `benchmark_pipeline.py` measures HTTP acceptance separately from background event processing completion by querying the configured benchmark database. Set `LIGHTHOUSE_BENCHMARK_DATABASE_URL` to report processing and outbox creation-to-dispatch latency; it does not measure WebSocket delivery or alert completion.
- The pipeline benchmark counts retries from persisted event `processing_attempts` and outbox `attempt_count` (attempts beyond each first attempt). Its retry rate is total event-processing plus outbox-dispatch retries divided by all such persisted attempts. Its processing failure rate is failed completed event-processing attempts divided by completed processing attempts; active attempts are excluded. HTTP failures are reported separately and are not treated as retries.

Set `LIGHTHOUSE_BENCHMARK_USERNAME`, `LIGHTHOUSE_BENCHMARK_PASSWORD`, and optionally `LIGHTHOUSE_BENCHMARK_URL`, `LIGHTHOUSE_BENCHMARK_EVENTS`, and `LIGHTHOUSE_BENCHMARK_CONCURRENCY` in the shell before running a benchmark. Benchmarks report measured samples only; no baseline or expected improvement is assumed.

Prometheus scrapes API metrics at `/metrics` and the Celery worker's internal `/metrics` endpoint on port `8001`. The worker endpoint is container-network-only. Grafana provisions its Prometheus datasource and the **Lighthouse Event Pipeline** dashboard from `grafana/provisioning/` and `grafana/dashboards/` at startup. Pipeline metric labels use only bounded state or pipeline names and contain no user or event identifiers.

---

## License

This project is licensed under the MIT License. See the [LICENSE](./LICENSE) file for details.
