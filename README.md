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
- **Application observability** — Prometheus metrics scraped from `/metrics`, visualized in Grafana (request latency, throughput, CPU/memory, runtime stats)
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
Client → FastAPI (Auth / Ingestion / Search / Alerts)
              │
              ├──► PostgreSQL          (system of record)
              ├──► Redis Pub/Sub       ──► WebSocket clients (live events/alerts)
              ├──► Celery Queue (Redis broker)
              │        └──► Celery Worker → Detection Engine → Alerts (PostgreSQL)
              │                                   └──► Elasticsearch → Kibana
              ├──► Celery Beat         (scheduled tasks, e.g. alert summaries)
              └──► /metrics            → Prometheus → Grafana
```

Full data flow, table design, and rationale behind each architectural decision are documented in [`ARCHITECTURE.md`](./ARCHITECTURE.md).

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

Create a `.env` file in the project root with the following variables:

```env
POSTGRES_USER=your_postgres_user
POSTGRES_PASSWORD=your_postgres_password
POSTGRES_DB=lighthouse
DATABASE_URL=postgresql://your_postgres_user:your_postgres_password@postgres:5432/lighthouse

REDIS_URL=redis://redis:6379/0
ELASTICSEARCH_URL=http://elasticsearch:9200

JWT_SECRET_KEY=your-secret-key
JWT_ALGORITHM=HS256
ACCESS_TOKEN_EXPIRE_MINUTES=30
REFRESH_TOKEN_EXPIRE_DAYS=7
```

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
| GET | `/metrics` | Prometheus metrics endpoint |

Full interactive documentation (Swagger UI) is available at `/docs` once the app is running.

---

## Benchmarks

The `benchmarks/` directory contains scripts for load-testing the ingestion and detection pipeline. Run them against a live instance to evaluate throughput and detection latency under load.

---

## License

This project is licensed under the MIT License. See the [LICENSE](./LICENSE) file for details.
