# Lighthouse

Lighthouse is a multi-user security event monitoring platform. Authenticated
users submit events; asynchronous workers evaluate detection rules, create
user-owned alerts, index events for search, and publish event and alert updates
to authenticated WebSocket clients. PostgreSQL is the source of truth.

The event pipeline uses a PostgreSQL transactional outbox to keep work durable
across API and worker failures. Redis is used as the Celery broker and as an
ephemeral Pub/Sub transport for live updates. Prometheus and Grafana expose
operational pipeline health; Elasticsearch and Kibana support event search and
analysis.

See [the architecture guide](app/docs/ARCHITECTURE.md) for verified component
responsibilities, processing and delivery state, recovery, and trade-offs.
See the [Fluent Bit integration guide](fluent-bit/README.md) for the collector
setup, secure credentials, Ubuntu journal access, and end-to-end verification.
See the [configuration reference](docs/CONFIGURATION.md) for backend, service,
frontend, and integration-test environment variables.

## Features

- JWT access tokens with password hashing and validation of expiry and claims.
- Authenticated event ingestion and user-scoped event list, lookup, and search.
- Brute-force and suspicious-authentication event rules, plus API-key request
  abuse detection.
- User-owned alerts with user-scoped listing, statistics, lookup, and resolution.
- Transactional outbox dispatch, processing leases, retry/backoff, recovery, and
  dead-letter handling.
- Administrator-only dead-letter inspection and audited redrive.
- Authenticated, user-specific event and alert WebSocket streams.
- PostgreSQL event storage and Elasticsearch event indexing/search.
- Host-based Fluent Bit collection of Linux SSH authentication events through
  the existing authenticated event pipeline.
- API and worker Prometheus metrics, with provisioned Grafana dashboard and
  Prometheus datasource.
- Docker Compose development stack, including Flower, Kibana, and monitoring.

## API-key abuse detection

Users can create API keys with `POST /auth/api-keys` using a JWT, list key
metadata with `GET /auth/api-keys`, and revoke a key with
`DELETE /auth/api-keys/{key_id}`. A new key is shown only in the create
response; Lighthouse stores only its SHA-256 hash. Send it as
`Authorization: Bearer <api-key>`. Existing JWTs and the configured Fluent Bit
credential keep their current behavior, but only active API keys are request
counting identities.

After an API key successfully authenticates to a protected HTTP endpoint,
Lighthouse tracks that request in a Redis sorted set for that key. An atomic
Lua script removes entries at or before the 10-second cutoff, adds the current
request, and detects the 101st request in the sliding window across workers.
Health checks, metrics, WebSockets, unauthenticated requests, invalid
credentials, JWT requests, and collector-authenticated requests are not
counted. Security event records are not used as request proxies.

The crossing request creates one HIGH-severity, user-owned `API_ABUSE` alert
for that API key's abuse episode. The alert and an eventless `PUBLISH_ALERT`
outbox intent commit together, so normal outbox retry and user-channel alert
delivery apply without creating a synthetic event. Subsequent requests in the
same episode do not duplicate an unresolved alert. A new alert can be created
after traffic falls below the threshold and a later burst crosses it again.
If Redis is unavailable, the request continues (fail-open); Lighthouse logs a
sanitized warning and API-abuse counting is temporarily unavailable.

The API exposes `lighthouse_api_abuse_requests_observed_total`,
`lighthouse_api_abuse_threshold_violations_total`, and
`lighthouse_api_abuse_alerts_generated_total`. These counters have no
credential, user, or IP labels. Automated unit tests run with:

```bash
.venv/bin/python -m pytest -q tests/test_api_abuse.py
```

The test uses isolated in-memory Redis behavior by default. To additionally
exercise the Lua script against Redis, set `LIGHTHOUSE_TEST_REDIS_URL` to the
local test Redis database `redis://127.0.0.1:6379/15`; the integration test
uses a unique credential scope and deletes only its two own keys.

For a controlled read-only traffic simulation against an environment where
you have permission to test, create an API key and provide it without putting
it in command history:

```bash
read -rsp "Lighthouse API key: " LIGHTHOUSE_API_KEY
printf '\n'
export LIGHTHOUSE_API_KEY
export LIGHTHOUSE_API_BASE_URL=http://localhost:8000
.venv/bin/python benchmarks/simulate_api_abuse.py --requests 101 --window-seconds 10
unset LIGHTHOUSE_API_KEY
```

The script sends authenticated `GET /events` requests only and prints request
and response-status totals, never the key. Request count must exceed 100.

## Technology

| Area | Technology |
|---|---|
| API and validation | Python 3.12, FastAPI, Pydantic |
| Persistence and migrations | PostgreSQL, SQLAlchemy, Alembic |
| Background processing | Celery, Celery Beat, Flower |
| Broker and live transport | Redis, Redis Pub/Sub, WebSockets |
| Event search | Elasticsearch, Kibana |
| Application monitoring | Prometheus, Grafana |
| Authentication | JWT (`python-jose`), bcrypt password hashing |
| Local development | Docker, Docker Compose |

## Event-processing flow

1. A user authenticates and submits an event to the API, or a configured
   Fluent Bit collector submits a batch for its server-assigned owner.
2. The API validates the payload and atomically persists the event plus
   `PROCESS_EVENT` and `PUBLISH_EVENT` outbox records in PostgreSQL.
3. Celery Beat schedules the outbox dispatcher. The dispatcher claims available
   rows using PostgreSQL locks and leases, then queues event processing or
   performs the relevant side effect.
4. A Celery worker claims the event, runs user-scoped detection rules, and
   transactionally persists any newly created alerts and follow-on
   `INDEX_EVENT` / `PUBLISH_ALERT` outbox records.
5. Elasticsearch indexing uses the stable event ID. Event and alert
   publications use the owning user's Redis channels; WebSocket clients
   authenticate with a bearer JWT header or a short-lived, one-use ticket
   before Redis subscription.
6. Event-processing state and outbox-delivery state are tracked separately.
   Transient failures are retried with bounded exponential backoff; expired
   leases are recovered; exhausted work is dead-lettered for administrator
   inspection and redrive.

The outbox makes dispatch attempts recoverable; it does not make Redis Pub/Sub
a durable subscriber queue. Redis Pub/Sub has no replay or consumer
acknowledgement, so disconnected clients can miss messages. If a publication
succeeds but recording the outbox completion fails, a retry can publish a
duplicate. Consumers should use stable event/alert identifiers for
deduplication where needed. Lighthouse does not claim exactly-once delivery.

The Stage 3 migration marked pre-existing events as processed rather than
replaying them, avoiding duplicate alerts when legacy processing had already
completed. Whether those older events' external side effects completed cannot
be reconstructed, so the migration does not automatically re-index or
re-publish historical events.

Historical benchmark results and limitations are retained in the
[benchmark reports](benchmarks/results/performance_comparison.md).

## Repository layout

```text
lighthouse/
├── app/
│   ├── crud/                 # Database access, ownership filters, redrive operations
│   ├── detection/            # User-scoped detection rules
│   ├── docs/                 # Architecture documentation
│   ├── models/               # SQLAlchemy models
│   ├── routers/              # Auth, event, alert, health, admin, WebSocket, metrics APIs
│   └── schemas/              # Pydantic request/response schemas
├── docs/                     # Configuration and evidence
├── alembic/
│   └── versions/             # Database migration history
├── benchmarks/
│   ├── results/              # Preserved Stage 4 and Stage 5 reports
│   └── *.py                  # Ingestion, pipeline, search, log, and WebSocket tools
├── grafana/
│   ├── dashboards/           # Provisioned Lighthouse dashboards
│   └── provisioning/         # Datasource and dashboard providers
├── tests/                    # Unit, API, tenant-isolation, pipeline, and integration tests
├── Dockerfile
├── docker-compose.yml
├── prometheus.yml
├── alembic.ini
├── requirements.txt
├── requirements-dev.txt
├── .env.example
└── README.md
```

## Setup

### Prerequisites

- Docker Engine and the Docker Compose v2 plugin (`docker compose`).
- Python 3.12 if running tests, benchmark clients, or Alembic commands locally.

### Configure and start

```bash
git clone https://github.com/snniharika/lighthouse.git
cd lighthouse
cp .env.example .env
```

Edit `.env` before starting. Set a strong PostgreSQL password and keep it
consistent with `DATABASE_URL`; for service-to-service connections in Compose,
the database hostname and port are `db:5432`. Generate a JWT key with:

```bash
python3 -c "import secrets; print(secrets.token_urlsafe(48))"
```

Replace the placeholder `JWT_SECRET_KEY` with the generated value. The
application rejects the placeholder. Do not commit `.env`.

The committed Compose file publishes development-service ports on
`127.0.0.1`; container-to-container communication continues to use service
names and internal ports. PostgreSQL's default host port is `5432`. If a
machine-local Compose override maps another host port, use that port for host
tools such as benchmark database connections; it does not change the
container-side `db:5432` URL.

```bash
docker compose up --build -d
docker compose ps
docker compose exec api alembic upgrade head
```

The API container does not automatically apply database migrations. Run the
migration command explicitly for a new or upgraded database.

### Local Compose security boundary

The supplied Compose stack is for local development, not a production-hardened
deployment. Its published service ports bind to loopback. Elasticsearch has
security disabled, and the Compose Redis service has no authentication
configured. These services also have no configured TLS. Do not expose this
stack remotely as-is. Before remote access, configure authentication, TLS,
network restrictions, and appropriate access controls for every exposed
service.

### Python environment for local tests and tools

```bash
python3.12 -m venv .venv
.venv/bin/python -m pip install --upgrade pip
.venv/bin/pip install -r requirements-dev.txt
```

### PostgreSQL event-pipeline integration tests

The PostgreSQL pipeline integration suite exercises PostgreSQL, Redis, and
Elasticsearch directly; it does not replace these integrations with mocks.
It requires a dedicated PostgreSQL database named `lighthouse_stage3_review`,
owned by `lighthouse_user`, reachable at `127.0.0.1:5433`. This is separate
from the regular Compose development database (`lighthouse` on host port
`5432`); do not point the tests at the development database. The example below
creates a standalone PostgreSQL 16 container with its own named data volume.
The password is read without echoing and is not placed in the command history.

On first use, start only the required Redis and Elasticsearch Compose services
and provision the dedicated test database:

```bash
docker compose up -d redis elasticsearch

read -rsp "New integration-test PostgreSQL password: " LIGHTHOUSE_TEST_POSTGRES_PASSWORD
printf '\n'
export POSTGRES_PASSWORD="$LIGHTHOUSE_TEST_POSTGRES_PASSWORD"
docker run --detach \
  --name lighthouse-postgres-integration \
  --publish 127.0.0.1:5433:5432 \
  --env POSTGRES_DB=lighthouse_stage3_review \
  --env POSTGRES_USER=lighthouse_user \
  --env POSTGRES_PASSWORD \
  --volume lighthouse_postgres_integration_data:/var/lib/postgresql/data \
  postgres:16
unset POSTGRES_PASSWORD
docker exec lighthouse-postgres-integration \
  pg_isready -U lighthouse_user -d lighthouse_stage3_review
```

Wait until `pg_isready` reports that PostgreSQL is accepting connections. For
subsequent runs, use `docker start lighthouse-postgres-integration` instead of
creating another container. The test suite requires Redis at
`127.0.0.1:6379`, database **15**, and Elasticsearch at `127.0.0.1:9200`.

The test class creates a uniquely named PostgreSQL schema and drops only that
schema during teardown. The real Celery subprocess receives a database URL
whose `search_path` is that schema, and uses a unique Redis queue on database
15. Redis Pub/Sub tests use unique user channels; the suite never flushes Redis.
The Elasticsearch retry test writes to a uniquely named
`lighthouse-test-events-*` index and removes only that index, leaving the
application's `lighthouse-events` index untouched. No Docker volumes or
databases are removed.

Set the connection variables without echoing the database password or placing
it in the command history. The URL is held in the current shell environment
only:

```bash
read -rsp "Password for lighthouse_user: " LIGHTHOUSE_TEST_POSTGRES_PASSWORD
printf '\n'
export LIGHTHOUSE_TEST_POSTGRES_URL="$(
  LIGHTHOUSE_TEST_POSTGRES_PASSWORD="$LIGHTHOUSE_TEST_POSTGRES_PASSWORD" \
  .venv/bin/python -c 'import os; from sqlalchemy.engine import URL; print(URL.create("postgresql+psycopg2", username="lighthouse_user", password=os.environ["LIGHTHOUSE_TEST_POSTGRES_PASSWORD"], host="127.0.0.1", port=5433, database="lighthouse_stage3_review").render_as_string(hide_password=False))'
)"
unset LIGHTHOUSE_TEST_POSTGRES_PASSWORD
export LIGHTHOUSE_TEST_REDIS_URL=redis://127.0.0.1:6379/15
export LIGHTHOUSE_TEST_ELASTICSEARCH_URL=http://127.0.0.1:9200
.venv/bin/python -m pytest -q tests/test_event_pipeline_postgres.py
.venv/bin/python -m pytest -q tests
```

The Redis and Elasticsearch URLs default to these local test endpoints, but
setting them explicitly makes the integration configuration visible. The test
setup rejects non-local services, a Redis database other than 15, and a
PostgreSQL connection that does not match the test database, user, and port.
The first command runs the PostgreSQL integration file; the second runs the
complete Python test suite, including that integration file.

### Local service URLs

| Service | URL |
|---|---|
| Swagger UI | <http://localhost:8000/docs> |
| Prometheus | <http://localhost:9090> |
| Grafana | <http://localhost:3000> |
| Kibana | <http://localhost:5601> |
| Flower | <http://localhost:5555> |
| API readiness | <http://localhost:8000/health/ready> |
| API metrics | <http://localhost:8000/metrics> |

The Celery worker exposes its metrics endpoint on container-network-only port
`8001`; it is scraped by Prometheus and is not published to the host.

### Prometheus and Grafana

The local service table above lists the Prometheus and Grafana endpoints.
Prometheus's current scrape configuration polls `api:8000/metrics`
(`lighthouse-api`) and `celery_worker:8001/metrics`
(`lighthouse-celery-worker`) every 15 seconds.
The existing provisioned Grafana dashboard is **Lighthouse Event Pipeline** at
<http://localhost:3000/d/lighthouse-event-pipeline/lighthouse-event-pipeline>.
The dashboard UID is `lighthouse-event-pipeline`.

These are application and pipeline metrics only. The current Prometheus
configuration does not independently scrape PostgreSQL, Redis, Elasticsearch,
Kibana, or host-level metrics, and it does not add health probes for those
services.

### Kibana Discover

Use the local Kibana URL in the service table above. A Kibana data view is
**not** provisioned automatically. In Kibana, open **Stack Management →
Kibana → Data Views**, choose **Create data view**, set the index pattern to
`lighthouse-events`, and select `timestamp` as the time field. Save the data
view, then open **Discover** and select it to inspect indexed Lighthouse
events. Events appear after the asynchronous Elasticsearch indexing step; the
PostgreSQL record remains canonical.

## Configuration

See the [configuration reference](docs/CONFIGURATION.md) for required and
optional backend, service, authentication, pipeline, collector, frontend, and
integration-test variables, including their defaults and consumers. Keep
secrets in local environment configuration; do not put credentials in Vite
variables.

## API overview

Registration and login are public. The health and metrics endpoints do not
require JWT authentication. Normal protected HTTP endpoints require
`Authorization: Bearer <access-token>` or an active user-owned API key; event
ingestion also accepts the configured `X-Lighthouse-Ingestion-Token` collector
credential. Login accepts form-encoded `username` and `password`. Event and
alert reads are scoped to the authenticated user; an event or alert belonging
to another user is returned as not found. Elasticsearch search is also
filtered by the authenticated user's ID.

| Method | Path | Purpose / access |
|---|---|---|
| `POST` | `/auth/register` | Register a user |
| `POST` | `/auth/login` | Exchange form credentials for an access token |
| `POST` | `/auth/api-keys` | JWT-authenticated API-key creation; returns the new key once |
| `GET` | `/auth/api-keys` | JWT-authenticated list of caller-owned key metadata |
| `DELETE` | `/auth/api-keys/{key_id}` | JWT-authenticated revocation of a caller-owned key |
| `POST` | `/auth/ws-ticket` | JWT-authenticated request for a short-lived WebSocket ticket |
| `POST` | `/events/ingest` | JWT-authenticated event ingestion or configured Fluent Bit collector ingestion |
| `GET` | `/events` | List the caller's events; optional severity, source, time range, and pagination (`skip` >= 0, `limit` 1–100; default 20) |
| `GET` | `/events/search` | Search the caller's indexed events in Elasticsearch; optional `q`, severity, and limit |
| `GET` | `/events/{event_id}` | Retrieve one of the caller's events |
| `GET` | `/alerts` | List the caller's alerts with pagination (`skip` >= 0, `limit` 1–100; default 20) |
| `GET` | `/alerts/stats` | Caller-scoped alert counts |
| `GET` | `/alerts/{alert_id}` | Retrieve one of the caller's alerts |
| `PATCH` | `/alerts/{alert_id}/resolve` | Resolve one of the caller's alerts |
| `WS` | `/ws/stream` | Authenticated caller's event stream |
| `WS` | `/ws/alerts` | Authenticated caller's alert stream |
| `GET` | `/health/redis` | Redis connectivity check |
| `GET` | `/health/ready` | PostgreSQL, Redis, and Elasticsearch dependency readiness |
| `GET` | `/metrics` | API HTTP and pipeline metrics |
| `GET` | `/admin/dead-letters` | Administrator-only dead-letter inspection |
| `POST` | `/admin/dead-letters/events/{event_id}/redrive` | Administrator-only event redrive |
| `POST` | `/admin/dead-letters/outbox/{outbox_id}/redrive` | Administrator-only outbox-message redrive |

For WebSockets, send a normal access JWT in the `Authorization: Bearer` header;
access JWTs are not accepted as query-parameter credentials. Browser clients
can instead call `POST /auth/ws-ticket` with JWT authentication and pass the
returned opaque ticket in the WebSocket `ticket` query parameter. A ticket
expires after 30 seconds and is consumed once; it is not an access JWT.
Collector ownership is selected by the server-configured
`FLUENT_BIT_INGEST_USER_ID`, never by a request-body user ID. The readiness
endpoint does not prove a Celery worker is alive or processing work. It checks
only PostgreSQL, Redis, and Elasticsearch.

Dead-letter endpoints require an authenticated user whose `is_admin` database
flag is true. There is no public endpoint for granting administrator access.
Redrive is recorded in the audit table and is allowed only for dead-lettered
work.

## Performance and benchmarking

The recorded runs are workload-specific observations, not a controlled
before/after comparison. The final Stage 5 burst accepted 10,000 events at
166.75 events/s (acceptance P95 167.20 ms) and processed them at 44.06
events/s (processing P95 158.57 s; outbox P95 159.36 s). At a sustained offered
load of 50 events/s, the single-worker setup accepted and processed 9,000
events, but backlog grew during ingestion and drained only after the load
stopped. This does not show that one worker can sustain 50 events/s without
backlog growth.

| Profile | Acceptance throughput | Processing throughput | Acceptance P95 | Processing P95 | Outbox P95 |
|---|---:|---:|---:|---:|---:|
| Stage 4 baseline (50 events) | 63.03 events/s | 10.86 events/s | 162.40 ms | 3.71 s | 4.11 s |
| Stage 5 initial profile (100 events) | 133.64 events/s | 11.02 events/s | 60.51 ms | 8.06 s | 9.85 s |
| Stage 5 final burst (10,000 events) | 166.75 events/s | 44.06 events/s | 167.20 ms | 158.57 s | 159.36 s |
| Stage 5 sustained (50 events/s, 180 s) | 50.00 events/s | 35.81 events/s | 12.87 ms | 69.59 s | 64.03 s |

Workload size, arrival pattern, request concurrency, and retained configuration
differ between these runs; the Stage 5 initial profile's request concurrency is
unknown. Do not interpret the table as a causal performance comparison.
Detailed methodology, retry/failure denominators, backlog observations,
resource samples, and limitations are preserved in the
[Stage 4 baseline](benchmarks/results/stage4_baseline.md),
[Stage 5 burst](benchmarks/results/stage5_burst_10000.md),
[Stage 5 sustained-load report](benchmarks/results/stage5_sustained_load.md),
and [comparison notes](benchmarks/results/performance_comparison.md).

Run benchmark scripts only against a live disposable/test instance. Create a
test account and set its credentials in the environment; scripts do not print
the password or access token. The API benchmark limit is normally 120
requests/minute. Configure a higher `EVENT_INGEST_RATE_LIMIT_PER_MINUTE` in
the benchmark API environment for the intended test rate (set it in `.env`,
then recreate the API container so the setting is loaded). For example, use
`12000` for the recorded 10,000-event workload. Do not raise it in a normal-use
deployment to compensate for an uncontrolled load.

```bash
.venv/bin/python -m pip install -r requirements.txt
export LIGHTHOUSE_BENCHMARK_URL=http://localhost:8000
export LIGHTHOUSE_BENCHMARK_USERNAME=benchmark-user
export LIGHTHOUSE_BENCHMARK_PASSWORD='use-a-test-account-password'

# HTTP acceptance only; defaults to 10,000 requests and concurrency 5.
.venv/bin/python benchmarks/benchmark_ingest.py

# HTTP acceptance plus persisted background results. Point this at the same
# disposable database as the API; use its host port (5432 by default).
export LIGHTHOUSE_BENCHMARK_DATABASE_URL='postgresql://user:password@localhost:5432/test_db'
LIGHTHOUSE_BENCHMARK_EVENTS=10000 \
LIGHTHOUSE_BENCHMARK_CONCURRENCY=20 \
LIGHTHOUSE_BENCHMARK_COMPLETION_TIMEOUT=900 \
.venv/bin/python benchmarks/benchmark_pipeline.py

# Compare user-scoped PostgreSQL list and Elasticsearch search latency.
.venv/bin/python benchmarks/benchmark_search.py --iterations 100
```

If a local Compose override uses host port `5433`, use `localhost:5433` in
`LIGHTHOUSE_BENCHMARK_DATABASE_URL`; the API's container-side URL remains
`db:5432`. `benchmark_ingest.py` measures HTTP acceptance only.
`benchmark_pipeline.py` separates HTTP acceptance from persisted processing
and outbox dispatch; it does not measure WebSocket delivery or alert completion.
The benchmark output's retry rate is retries divided by event-processing plus
outbox-dispatch attempts; processing failure rate is failed divided by
event-processing attempts with known outcomes. Background latency uses
persisted timestamps.

`analyze_processing_latency.py <log-file>` summarizes legacy/current worker
log fields `processing=12.3ms` and `processing_ms=12.3`; it is for archived
logs, not the primary Stage 5 benchmark reports. `debug_alert_ws.py` connects
to `/ws/alerts` using `LIGHTHOUSE_TOKEN`; optionally set
`LIGHTHOUSE_WS_URL` to a `ws://` or `wss://` endpoint. The obsolete
`end_to_end=...ms` log analyzer was removed because current end-to-end
processing and outbox percentiles are measured from persisted benchmark data.

Prometheus and Grafana endpoints, exact scrape targets, dashboard URL, and
monitoring limitations are documented in [Prometheus and Grafana](#prometheus-and-grafana).
Metric labels use bounded state or pipeline names and do not contain user or
event identifiers.

## Operations

### Dead-letter inspection and redrive

Only users with `users.is_admin = true` can access the administrator
dead-letter endpoints. New accounts are not administrators. The repository
provides no seed command or public grant endpoint; the supported local
bootstrap is a trusted operator updating the database after verifying the
intended account. Use the configured Compose PostgreSQL credentials to open a
local database session:

```bash
docker compose exec db sh -lc 'psql -U "$POSTGRES_USER" -d "$POSTGRES_DB"'
```

In that session, start a transaction and verify the account:

```sql
BEGIN;
SELECT id, username, is_admin
FROM users
WHERE username = 'operator-account'
FOR UPDATE;
```

Only after verifying the selected row, run the update in the same session:

```sql
UPDATE users
SET is_admin = TRUE
WHERE username = 'operator-account'
RETURNING id, username, is_admin;
```

Confirm the returned row is the intended account, then issue `COMMIT` in the
same session. If it is not, issue `ROLLBACK` instead. Do not grant
administrator status to an unverified account.

The inspection response includes identifiers, state, attempt counts, and
sanitized failure text, and omits event payloads and tenant identifiers.
Redrive is transactional, records the operator and previous attempt counts in
`event_redrives`, and is permitted only from a dead-letter state. Event
processing is idempotent, while external effects may be delivered more than
once.

### Health and recovery

`/health/ready` reports PostgreSQL, Redis, and Elasticsearch dependency health
and returns HTTP 503 unless all are reachable. It is not a Celery worker
liveness check. Celery Beat dispatches outbox work every second and runs stale
event/outbox recovery every 30 seconds. A separate reconciliation task runs
every 60 seconds; if an event remains `PENDING` beyond the configured
600-second grace period after its `PROCESS_EVENT` message was dispatched, it
re-arms the existing outbox row. The examined, recovered, and failed-run
counters are exposed at `/metrics` as
`lighthouse_process_event_reconciliation_events_examined_total`,
`lighthouse_process_event_reconciliation_events_recovered_total`, and
`lighthouse_process_event_reconciliation_failures_total`. Workers use a
prefetch multiplier of one, and Compose grants them a five-minute graceful-stop
window; stale-lease recovery remains the fallback after an unclean worker exit.
Monitor backlog, retries, dead letters, and dependency failure metrics in
Grafana.

### Database migrations and backup

Apply migrations explicitly with `docker compose exec api alembic upgrade
head`. Before a deployment migration, take a database backup and verify a
restore using a disposable database. The current Alembic head is
`f31a9b74c2e8_add_event_metadata_and_ingestion_key`. From that head,
`alembic downgrade -1` runs its downgrade and drops the `events.metadata` and
`events.idempotency_key` columns and the per-user idempotency unique index.
Any metadata or idempotency keys stored in those columns are lost.

Downgrading one revision further runs
`a6c41d8e2f90_add_event_redrive_audit`'s downgrade. It drops the
`event_redrives` table and its audit records, the `events.processing_attempts_total`
column and its check constraint, and the `users.is_admin` column. These schema
changes discard event metadata, idempotency data, redrive history, cumulative
attempt history, and administrator assignments; a downgrade cannot reconstruct
them. Back up the database before downgrading, and verify any restore against
a disposable database. Backup/restore procedures have not been validated
against production data.

For a local Compose database, a backup can be created with:

```bash
docker compose exec -T db sh -c 'pg_dump -U "$POSTGRES_USER" "$POSTGRES_DB"' > lighthouse-backup.sql
```

Restore into an empty disposable or replacement database, not over an existing
database with user data:

```bash
docker compose exec -T db sh -c 'psql -v ON_ERROR_STOP=1 -U "$POSTGRES_USER" "$POSTGRES_DB"' < lighthouse-backup.sql
```

## License

MIT. See [LICENSE](LICENSE).
