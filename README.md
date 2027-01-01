# Lighthouse

Lighthouse is a multi-user security event monitoring platform. Authenticated
users submit events; asynchronous workers evaluate detection rules, create
user-owned alerts, index events for search, and publish event and alert updates
to authenticated WebSocket clients. PostgreSQL is the source of truth.

The event pipeline uses a PostgreSQL transactional outbox to keep work durable
across API and worker failures. Redis provides the Celery broker, expiring
API-abuse counters and WebSocket tickets, and ephemeral Pub/Sub transport for
live updates. Prometheus and Grafana expose operational pipeline health;
Elasticsearch and Kibana support event search and analysis.

See [the architecture guide](app/docs/ARCHITECTURE.md) for verified component
responsibilities, processing and delivery state, recovery, and trade-offs.
See the [Fluent Bit integration guide](fluent-bit/README.md) for the collector
setup, secure credentials, Ubuntu journal access, and end-to-end verification.
See the [configuration reference](docs/CONFIGURATION.md) for backend, service,
frontend, and integration-test environment variables.

## Features

- JWT access tokens with password hashing and validation of expiry and claims.
- User-owned API keys with one-time display, hash-only storage, listing, and revocation.
- Authenticated event ingestion and user-scoped event list, lookup, and search.
- Authentication-attempt brute-force and suspicious-authentication detection,
  submitted-event detection, and API-key request abuse detection.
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
response; the key has the `lhk_` prefix and 32 random bytes of secret material,
and Lighthouse stores only its SHA-256 hash. Send it as
`Authorization: Bearer <api-key>`. Existing JWTs and the configured Fluent Bit
credential keep their current behavior, but only active API keys are request
counting identities.

Every protected HTTP request whose bearer credential successfully resolves to
an active API key is tracked for that key, including requests later denied by
a JWT-only authorization check. This includes the successful HTTP request for
a WebSocket ticket; the WebSocket connection itself is not counted. An atomic
Lua script removes entries at or before the 10-second cutoff, adds the current
request, and detects the 101st request in the sliding window across workers.
Unauthenticated routes such as health and metrics, invalid credentials, JWT
traffic, and collector-token ingestion are not counted. Security event records
are not used as request proxies.

The crossing request creates one HIGH-severity, user-owned `API_ABUSE` alert
for that API key's abuse episode. The alert and an eventless `PUBLISH_ALERT`
outbox intent commit together, so normal outbox retry and user-channel alert
delivery apply without creating a synthetic event. Subsequent requests in the
same episode do not duplicate an unresolved alert. A new alert can be created
after the previous alert is resolved, traffic falls below the threshold, and a
later burst crosses it again.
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
and response-status totals, never the key. `--window-seconds` controls the
client's send schedule, not the detector's fixed 10-second window; network and
server scheduling can change actual arrival times. Use the automated tests for
deterministic boundary checks and inspect the user's alerts after a live run.
After the controlled run, revoke the temporary key using the user's JWT and
the key ID returned by its creation response:

```bash
read -rsp "Owner access token: " LIGHTHOUSE_ACCESS_TOKEN
printf '\n'
read -rp "API key ID: " LIGHTHOUSE_API_KEY_ID
export LIGHTHOUSE_ACCESS_TOKEN LIGHTHOUSE_API_KEY_ID
curl --fail-with-body -X DELETE \
  -H "Authorization: Bearer ${LIGHTHOUSE_ACCESS_TOKEN}" \
  http://localhost:8000/auth/api-keys/${LIGHTHOUSE_API_KEY_ID}
unset LIGHTHOUSE_ACCESS_TOKEN LIGHTHOUSE_API_KEY_ID
```

## Authentication-attempt detection

Lighthouse records every login attempt that reaches authentication, including
successful logins, incorrect passwords for existing accounts, and unknown
usernames. Known-account attempts also create normalized `failed_login` or
`successful_login` Events and enter the normal event/outbox pipeline. Unknown
usernames are stored in the dedicated `authentication_attempts` table with no
submitted username or password and no ordinary-user owner; this avoids
assigning unknown-account traffic to an unrelated user. The existing outbox
processor evaluates these records and persists resulting alerts transactionally.
Unowned unknown-username brute-force alerts are visible and delivered only to
administrators.

The source IP comes from the direct ASGI client connection (`request.client.host`).
Forwarded headers such as `X-Forwarded-For` are not trusted by Lighthouse.
When deploying behind a reverse proxy, configure Uvicorn's trusted proxy
addresses explicitly and restrict direct access to the API to that proxy.

The login endpoint's SlowAPI limit is 15 requests per minute per source IP.
This allows 11 validated failures to reach the detection threshold while
retaining IP-based throttling. Requests rejected by that limiter do not reach
credential validation and are not recorded as authentication attempts.

## Detection rules

| Alert type | Implemented condition | Identity and window | Severity / behavior |
|---|---|---|---|
| `API_ABUSE` | More than 100 authenticated requests | Active API-key ID; sliding 10 seconds | HIGH; per-key abuse episodes are deduplicated while unresolved. |
| `BRUTE_FORCE` | At least 11 matching failures | Same known user and source IP, or unknown usernames grouped by source IP; 60 seconds | HIGH; one unresolved alert per identity/source. |
| `SUSPICIOUS_AUTH` | A successful login after at least 50 matching failures | Same known user and source IP; 24 hours | CRITICAL; one unresolved alert per user/source. |

The authentication-attempt rules operate on records created by Lighthouse's
login handler. The existing event-driven rules remain available for submitted
security Events and do not treat arbitrary Event sources as API-key identities.
Brute-force detection uses strictly more than 10 failures in the 60-second
window. The alert list accepts `alert_type` (`BRUTE_FORCE`, `API_ABUSE`, or
`SUSPICIOUS_AUTH`), `severity` (`LOW`, `MEDIUM`, `HIGH`, or `CRITICAL`),
`status` (`OPEN` or `RESOLVED`), inclusive UTC calendar dates
`start_date=YYYY-MM-DD` and `end_date=YYYY-MM-DD`, plus `skip` and `limit`.
Date bounds must be valid and `start_date` must not follow `end_date`.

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

1. A user submits an event, a configured Fluent Bit collector submits a batch
   for its server-assigned owner, or a login attempt reaches authentication.
2. The API atomically persists events and their outbox records. Login attempts
   are persisted with `PROCESS_AUTH_ATTEMPT`; known-user login attempts also
   create normalized authentication Events and their normal event outbox rows.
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
- Docker Engine and Docker Compose v2.24 or newer (`docker compose`).
- Python 3.12 and pip if running tests, benchmark clients, or Alembic commands
  locally.
- Node.js and npm if running the frontend outside Docker. The frontend
  container uses Node.js 22.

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
names and internal ports. The regular Lighthouse PostgreSQL service uses host
port `5432`. The separate integration-test PostgreSQL container uses host port
`5433`; it is not the Compose `db` service and has its own data volume.

```bash
docker compose up --build -d
docker compose ps
docker compose exec db sh -lc 'pg_isready -U "$POSTGRES_USER" -d "$POSTGRES_DB"'
docker compose exec api alembic upgrade head
```

The API container does not automatically apply database migrations. Run the
migration command explicitly for a new or upgraded database.
This applies the authentication-attempt schema revision as well; existing
event and alert records are preserved.
Compose waits for PostgreSQL, Redis, and Elasticsearch health before starting
the API or worker. The API readiness check uses `/health/ready`; Prometheus
waits for the API and worker, Grafana waits for Prometheus, and Kibana waits for
Elasticsearch. `docker compose ps` shows each service's health state.

The API is available at <http://localhost:8000>; interactive OpenAPI
documentation is at <http://localhost:8000/docs> and the ReDoc view is at
<http://localhost:8000/redoc>. Compose binds these development ports to
loopback on the host.

### Start the frontend locally

In another terminal, from the repository root:

```bash
cd frontend
cp -n .env.example .env
npm ci
npm run dev
```

Open <http://localhost:5173>. Vite proxies `/api` HTTP and WebSocket requests
to `http://127.0.0.1:8000`. See the [frontend guide](frontend/README.md) for a
static production build and deployment proxy notes. `VITE_*` values are
embedded in the browser bundle and must never contain secrets.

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

### Run the backend tests

Most tests use in-memory SQLite, test doubles, and mocked external clients; no
Compose service is needed for this group:

```bash
.venv/bin/python -m pytest -q --ignore=tests/test_event_pipeline_postgres.py
```

The optional real-Redis API-abuse test in `tests/test_api_abuse.py` is skipped
unless `LIGHTHOUSE_TEST_REDIS_URL` is set. Use a disposable test Redis
database, preferably database 15, and run
`.venv/bin/python -m pytest -q tests/test_api_abuse.py` to include it. The
separate PostgreSQL pipeline integration file additionally requires the
PostgreSQL, Redis, and Elasticsearch test services described below. The full
suite therefore requires those services and the required test variables.

The frontend's production build can be checked separately:

```bash
cd frontend
npm ci
npm run build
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

The API's HTTP instrumentation exports `http_requests_total` with bounded
`handler`, grouped `status` (`2xx`, `4xx`, etc.), and `method` labels;
`http_request_duration_seconds` with `handler` and `method` labels; and
`http_request_duration_highr_seconds` without labels. The API also exports
application/pipeline metrics. Examples for Prometheus's expression browser:

```promql
# HTTP requests per second, across the API handlers
sum(rate(http_requests_total[5m]))

# Fraction of observed HTTP requests returning 4xx or 5xx responses
sum(rate(http_requests_total{status=~"4xx|5xx"}[5m]))
/
sum(rate(http_requests_total[5m]))

# API p95 latency from the high-resolution, unlabeled histogram
histogram_quantile(
  0.95,
  sum(rate(http_request_duration_highr_seconds_bucket[5m])) by (le)
)

# API-key requests and alert-generation rates
sum(rate(lighthouse_api_abuse_requests_observed_total[5m]))
sum(rate(lighthouse_api_abuse_alerts_generated_total[5m]))
```

HTTP request metrics include every instrumented HTTP route, while the
API-abuse counters include only successfully authenticated API-key requests.
The provisioned dashboard currently focuses on event processing and outbox
health; it does not contain API-abuse panels.

### Kibana and Elasticsearch

Use the local Kibana URL in the service table above. A Kibana data view is
**not** provisioned automatically. In Kibana, open **Stack Management →
Kibana → Data Views**, choose **Create data view**, set the index pattern to
`lighthouse-events`, and select `timestamp` as the time field. Save the data
view, then open **Discover** and select it to inspect indexed Lighthouse
events. Events appear after the asynchronous Elasticsearch indexing step; the
PostgreSQL record remains canonical.

The index is created by the API at startup with mappings for `source`
(`keyword`), `severity` (`keyword`), `message` (`text`), `timestamp` (`date`),
`user_id` (`integer`), and `metadata` (`object`, with Elasticsearch dynamic
mapping for its contents). The outbox indexes each document with the stable
PostgreSQL event ID. The authenticated `GET /events/search` API searches
`message` using a match query, filters by the caller's `user_id`, and accepts
optional `q`, `severity`, and `limit` parameters. It returns `count` and
`results`; only indexed events appear.

No Kibana dashboard or data view is provisioned. The manually maintained
Lighthouse dashboard (a Kibana saved object outside this repository) contains
**Event Volume Over Time**, **Events by Severity**, **Events by Event Type**,
and **Top Source IP Addresses**. To recreate it, use Lens or Kibana
Visualize against the `lighthouse-events` data view: use `timestamp` as a date
histogram for event volume, `severity` as a terms bucket, the dynamically
mapped `metadata.event_type.keyword` as a terms bucket for event type, and
`source` as a terms bucket for source address. Add those visualizations to a
new dashboard and save it manually. `source` is a general event field, so it
represents an IP only when producers populate it with an address. The event
type is carried in metadata by the Fluent Bit integration; other producers
may omit it.

### Kibana Dashboard

Lighthouse includes an exported Kibana dashboard with visualizations for event volume, severity, event types and source IP addresses. To import the dashboard and its saved objects, follow the [Kibana Setup Guide](docs/KIBANA_SETUP.md).

## Configuration

See the [configuration reference](docs/CONFIGURATION.md) for required and
optional backend, service, authentication, pipeline, collector, frontend, and
integration-test variables, including their defaults and consumers. Keep
secrets in local environment configuration; do not put credentials in Vite
variables.

## API overview

Registration and login are public. Login accepts
`application/x-www-form-urlencoded` fields `username` and `password`.
Protected HTTP routes accept `Authorization: Bearer <JWT>` or, where API-key
authentication is permitted, `Authorization: Bearer <API-key>`. Only JWTs can
create, list, or revoke API keys. The event ingestion route additionally
accepts the configured `X-Lighthouse-Ingestion-Token` collector credential.
That collector token is not a user API key and works only for event ingestion;
send it without an `Authorization` credential (supplying both is rejected).
Event and alert reads are scoped to the authenticated user; an event or alert
owned by another user is returned as not found. Elasticsearch search is also
filtered by the authenticated user's ID. The current ownership boundary is a
Lighthouse user account; the schema does not define a separate organization or
tenant entity.

| Method | Path | Purpose / access |
|---|---|---|
| `GET` | `/` | Public API process response: `{"status":"running"}` |
| `POST` | `/auth/register` | Public; JSON `{username,email,password}`; `201` with user ID, username, email, and creation time; duplicate username/email returns `400`. |
| `POST` | `/auth/login` | Public; form fields `username`, `password`; `200` with `access_token` and `token_type`; bad credentials `401`; IP limit `15/minute` (`429` when exceeded). |
| `POST` | `/auth/api-keys` | JWT only; JSON `{"name":"<label>"}`; `201` returns key metadata and the raw `api_key` once, with `Cache-Control: no-store`; name length 1–64. |
| `GET` | `/auth/api-keys` | JWT only; returns caller-owned key metadata, including revoked keys; never returns the key or hash. |
| `DELETE` | `/auth/api-keys/{key_id}` | JWT only; revokes a caller-owned active key; `204`, or `404` if absent, already revoked, or owned by another user. |
| `POST` | `/auth/ws-ticket` | Authenticated with JWT or active API key; `200` with one-use `ticket` and `expires_in: 30`; Redis failure returns `503`. |
| `POST` | `/events/ingest` | JWT or API key, or configured collector header; one event or 1–100 event JSON array; `202` with event response(s); IP limit defaults to `120/minute`. |
| `GET` | `/events` | Authenticated; caller's events; optional `severity`, `source`, `start_time`, `end_time`, `skip` (≥0, default 0), `limit` (1–100, default 20). |
| `GET` | `/events/search` | Authenticated; caller's indexed events; optional `q`, `severity`, `limit` (1–100, default 50); returns `count` (number returned) and `results`. |
| `GET` | `/events/{event_id}` | Authenticated; caller-owned event; `404` for another user's or absent event. |
| `GET` | `/alerts` | Authenticated; caller-owned alerts; optional `alert_type`, `severity`, `status` (`OPEN`/`RESOLVED`), `start_date`, `end_date`, `skip` (≥0), and `limit` (1–100). |
| `GET` | `/alerts/stats` | Authenticated; caller-scoped total/resolved/unresolved and high/critical counts. |
| `GET` | `/alerts/{alert_id}` | Authenticated; caller-owned alert; `404` for another user's or absent alert. |
| `PATCH` | `/alerts/{alert_id}/resolve` | Authenticated; resolves a caller-owned alert and returns its updated representation; `404` if not owned/found. |
| `WS` | `/ws/stream` | User-specific event stream; JWT in the `Authorization: Bearer` header or a one-use ticket in `ticket` query parameter. |
| `WS` | `/ws/alerts` | User-specific alert stream; same authentication as `/ws/stream`. |
| `GET` | `/health/redis` | Public Redis connectivity check. |
| `GET` | `/health/ready` | Public PostgreSQL, Redis, and Elasticsearch dependency check; `503` if any dependency is unavailable. |
| `GET` | `/metrics` | Public API HTTP and pipeline metrics in Prometheus format. |
| `GET` | `/admin/dead-letters` | Administrator only; optional `limit` 1–500 (default 100); `401` unauthenticated, `403` non-admin. |
| `POST` | `/admin/dead-letters/events/{event_id}/redrive` | Administrator only; requeues dead-lettered event work; `202`, `404` absent, `409` ineligible. |
| `POST` | `/admin/dead-letters/outbox/{outbox_id}/redrive` | Administrator only; requeues a dead-lettered outbox message; `202`, `404` absent, `409` ineligible. |
| `GET` | `/docs`, `/redoc`, `/openapi.json` | FastAPI-generated interactive API references; no user authentication. |

Event JSON requires `source` (max 100 characters), `severity` (`LOW`,
`MEDIUM`, `HIGH`, or `CRITICAL`), and `message` (max 1000 characters).
Optional fields are timezone-aware `timestamp`, JSON `metadata` (up to 64 KiB
and nesting depth 16), and `idempotency_key` (max 255 characters). A batch is
an array of 1–100 such objects and is validated/persisted atomically. Invalid
payloads receive FastAPI's `422` validation response. SlowAPI rate-limit
responses use `429`.

Example event body (values are illustrative, not credentials):

```json
{
  "source": "198.51.100.24",
  "severity": "HIGH",
  "message": "failed_login",
  "timestamp": "2027-01-01T12:00:00Z",
  "metadata": {"event_category": "authentication"},
  "idempotency_key": "producer-record-unique-id"
}
```

An event response contains `id`, `source`, `severity`, `message`, `timestamp`,
`user_id`, and optional `metadata`. An alert response contains `id`,
`alert_type`, `severity`, `source_identifier`, `description`, `created_at`,
and `resolved`; alert statistics contain total, resolved, unresolved,
high-severity, and critical-severity counts. API-key list responses contain
`id`, `name`, `created_at`, and `revoked_at`; only the create response adds
`api_key`. All event and alert representations omit other users' records.
Alerts can be filtered by ID for lookup or listed with the optional type,
severity, status, date-range, and pagination query parameters described above.

Protected HTTP routes return `401` for missing or invalid authentication;
JWT-only API-key management returns `403` for API-key credentials. Event or
alert lookups outside the caller's ownership return `404`. The administrator
inspection response contains `events` and `outbox` arrays with IDs, state,
attempt counts, and sanitized error text; redrive returns the affected ID and
new state. Readiness returns dependency status, or `503` when a dependency is
unavailable.

Create a key with a JWT and retain the response's raw `api_key` securely; it
cannot be retrieved later. Use the exact bearer format for API-key requests:

```bash
curl --fail-with-body -X POST \
  -H "Authorization: Bearer ${LIGHTHOUSE_ACCESS_TOKEN}" \
  -H "Content-Type: application/json" \
  -d '{"name":"controlled-test-key"}' \
  http://localhost:8000/auth/api-keys

curl --fail-with-body \
  -H "Authorization: Bearer ${LIGHTHOUSE_API_KEY}" \
  http://localhost:8000/events
```

To revoke a key, use its returned `id` with the JWT-authenticated
`DELETE /auth/api-keys/{key_id}` endpoint. Revocation prevents subsequent
authentication; the key's metadata remains visible in the owner's key list.
The example simulation workflow above includes a revocation request; set
`LIGHTHOUSE_ACCESS_TOKEN` to the owner's JWT and `LIGHTHOUSE_API_KEY_ID` to
the returned key ID before running it.

For WebSockets, a JWT can be sent in the `Authorization: Bearer` header;
neither JWTs nor API keys are accepted as WebSocket query credentials.
Browser clients call `POST /auth/ws-ticket` with either supported HTTP bearer
credential and pass the returned opaque ticket in the WebSocket `ticket`
query parameter. A ticket expires after 30 seconds and is consumed once; it
is not an access JWT.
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

Use `localhost:5432` for `LIGHTHOUSE_BENCHMARK_DATABASE_URL` when benchmarking
the regular Compose database, or `localhost:5433` only when intentionally
targeting the separate integration-test database. The API's container-side
URL remains `db:5432`. `benchmark_ingest.py` measures HTTP acceptance only.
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
`72c3a6e19b4f_add_api_keys_and_eventless_alert_outbox`. The immediately
preceding revision is `f31a9b74c2e8_add_event_metadata_and_ingestion_key`.

Downgrades are destructive:

1. `72c3a6e19b4f` to `f31a9b74c2e8` removes API-key storage and eventless alert
   outbox support. Its downgrade deletes eventless outbox rows and eventless
   redrive audit rows.
2. `f31a9b74c2e8` to `a6c41d8e2f90` drops `events.metadata`,
   `events.idempotency_key`, and the per-user idempotency unique index.
3. `a6c41d8e2f90` to `91dc2b8a7f31` drops the `event_redrives` table and its
   audit records, `events.processing_attempts_total` and its check constraint,
   and `users.is_admin`.

Back up before downgrading and verify any restore against a disposable
database. Backup/restore procedures have not been validated against production
data.

For a local Compose database, a backup can be created with:

```bash
docker compose exec -T db sh -c 'pg_dump -U "$POSTGRES_USER" "$POSTGRES_DB"' > lighthouse-backup.sql
```

Restore into an empty disposable or replacement database, not over an existing
database with user data:

```bash
docker compose exec -T db sh -c 'psql -v ON_ERROR_STOP=1 -U "$POSTGRES_USER" "$POSTGRES_DB"' < lighthouse-backup.sql
```

## Security considerations and limitations

- The supplied Compose deployment is for local development. It binds service
  ports to host loopback, but Redis and Elasticsearch have no authentication
  configured and Elasticsearch explicitly runs with security disabled.
  Prometheus, Kibana, and Flower have no authentication configured by this
  project; Grafana uses image defaults and the project provisions no custom
  admin credentials. Do not expose this stack to untrusted networks.
- Use a unique PostgreSQL password and a random `JWT_SECRET_KEY` of at least
  32 bytes. Keep `.env`, collector credentials, and API keys out of source
  control, command history, browser bundles, and logs. API keys are shown only
  once and stored as SHA-256 hashes; revoke keys that may have been exposed.
- TLS termination, hardened service authentication/networking, backups,
  restore testing, secret rotation, and production access controls must be
  designed for the deployment environment. This repository does not establish
  production readiness.
- API abuse detection fails open when Redis is unavailable and can miss
  requests during the outage. Detection is fixed at 100 requests per 10
  seconds and is not configurable through environment variables.
- Login authentication attempts are recorded automatically and processed by
  the outbox pipeline. Existing event-driven rules remain separately available
  for submitted security events. The login route's 15-per-minute IP limit
  means rate-limited requests do not reach authentication or detection.
- Redis Pub/Sub is ephemeral; disconnected WebSocket clients have no replay.
  Outbox retries can produce duplicate external side effects. Lighthouse does
  not promise exactly-once delivery.
- Prometheus scrapes application and worker metrics only; infrastructure
  exporters and host-level metrics are not configured. Kibana's data view and
  dashboard require manual setup.
- The recorded benchmark results are workload-specific and do not establish
  production capacity or a controlled before/after improvement. See the
  [benchmark reports](benchmarks/results/performance_comparison.md).

## Future improvements

- Add service-level authentication, TLS, and infrastructure metrics for
  non-local deployments.
- Provision Kibana's data view and visualizations as versioned deployment
  assets, if that fits the intended operations model.
- Extend API-abuse panels in Grafana while retaining bounded metric labels.
- Add deployment-specific backup/restore and secret-rotation automation.

## License

MIT. See [LICENSE](LICENSE).
