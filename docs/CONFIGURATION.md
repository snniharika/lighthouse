# Configuration reference

This page describes environment variables read by the backend, Docker Compose,
the frontend, and the PostgreSQL event-pipeline integration tests. Values in
`.env.example` and `frontend/.env.example` are local-development examples;
copy and adapt them rather than committing a populated `.env`.

The backend Compose services load `.env` through `env_file`. Required
application values must be set there before starting the API and workers.
The [root README](../README.md) contains local startup, safe integration-test
provisioning, observability endpoints, and the Compose security boundary.

## A. Backend

| Variable | Required / default | Purpose and consumer | Secret? |
|---|---|---|---|
| `CORS_ALLOWED_ORIGINS` | Optional; empty when unset | Comma-separated values passed to FastAPI's CORS allowlist. For a separate frontend origin, use exact scheme/host origins; the application does not reject a wildcard value. | No |
| `PROMETHEUS_MULTIPROC_DIR` | Optional; unset by the application. Compose sets `/var/run/lighthouse-prometheus` for the worker. | Prometheus multiprocess directory. The Celery worker starts its metrics HTTP server only when this is set. Consumed by the backend worker and set in `docker-compose.yml`. | No |
| `PROMETHEUS_WORKER_PORT` | Optional; `8001` | Port for the Celery worker metrics HTTP server. Consumed by the backend worker; Compose exposes port `8001` only inside its network. Changing it also requires matching the Compose `expose` port and Prometheus scrape target. | No |

## B. PostgreSQL and Redis

| Variable | Required / default | Purpose and consumer | Secret? |
|---|---|---|---|
| `DATABASE_URL` | Required by the backend; no application default. `.env.example` shows the Compose form `postgresql://<user>:<password>@db:5432/lighthouse`. | SQLAlchemy connection string used by API and database-backed workers. Keep database, username, password, and hostname in sync with the PostgreSQL container settings. | Yes; contains database credentials. |
| `POSTGRES_USER` | Set for the supplied Compose setup; `.env.example` example: `lighthouse_example_user`. No Lighthouse application default. | Passed through `.env` to the PostgreSQL container for database initialization. | No |
| `POSTGRES_PASSWORD` | Required for the supplied local PostgreSQL setup; no project default. `.env.example` contains a replacement placeholder. | Passed through `.env` to the PostgreSQL container. Must match the password in `DATABASE_URL`. | Yes |
| `POSTGRES_DB` | Set for the supplied Compose setup; `.env.example` example: `lighthouse`. No Lighthouse application default. | Initial database name for the PostgreSQL container; keep it consistent with `DATABASE_URL`. | No |
| `REDIS_URL` | Required by the backend Redis client; no application default. `.env.example` example: `redis://redis:6379/0`. | Redis connection used for Celery and Redis operations by the API and workers. | Potentially; treat as sensitive if it contains credentials. |

The `POSTGRES_*` variables configure the Compose PostgreSQL container; they do
not configure the separate integration-test database on port `5433`.

## C. Elasticsearch

| Variable | Required / default | Purpose and consumer | Secret? |
|---|---|---|---|
| `ELASTICSEARCH_URL` | Required by the backend; no application default. `.env.example` example: `http://elasticsearch:9200`. | Elasticsearch client endpoint used by the API and worker. | Potentially; treat as sensitive if it contains credentials. |

The application index is `lighthouse-events`; it is not selected by an
environment variable.

## D. Authentication and rate limiting

| Variable | Required / default | Purpose and consumer | Secret? |
|---|---|---|---|
| `JWT_SECRET_KEY` | Required; no default. The placeholder in `.env.example` is rejected at startup. | HMAC signing and verification key for access JWTs. Consumed by the backend. | Yes |
| `JWT_ALGORITHM` | Optional; `HS256`. Allowed values: `HS256`, `HS384`, `HS512`. | JWT signing algorithm. Consumed by the backend. | No |
| `ACCESS_TOKEN_EXPIRE_MINUTES` | Optional; `30`. Must be an integer from `1` through `1440`. | Access-token lifetime in minutes. Consumed by the backend. | No |
| `EVENT_INGEST_RATE_LIMIT_PER_MINUTE` | Optional; `120`. Must be a positive integer. | IP-based event-ingestion limit per minute. Consumed by the backend. | No |

Generate `JWT_SECRET_KEY` locally, keep it in `.env`, and never commit or put
it in a `VITE_*` variable.

User API keys are provisioned and revoked through the JWT-protected
`/auth/api-keys` endpoints; they are not environment variables. Lighthouse
stores only a SHA-256 hash of each generated high-entropy key and shows the
plaintext only in the create response.

## E. Event processing and recovery

All variables in this table are optional backend settings. Their defaults
come from `app/reliability.py`; values must be positive integers. The outbox
lease must exceed the network-operation timeout.

| Variable | Default | Purpose and consumer | Secret? |
|---|---:|---|---|
| `EVENT_MAX_ATTEMPTS` | `5` | Maximum event-processing attempts; backend worker. | No |
| `EVENT_RETRY_BASE_SECONDS` | `5` | Initial event retry backoff; backend worker. | No |
| `EVENT_RETRY_MAX_SECONDS` | `300` | Maximum event retry backoff; backend worker. | No |
| `EVENT_PROCESSING_LEASE_SECONDS` | `300` | Event claim lease; backend worker and recovery task. | No |
| `OUTBOX_MAX_ATTEMPTS` | `10` | Maximum outbox dispatch attempts; backend worker/dispatcher. | No |
| `OUTBOX_RETRY_BASE_SECONDS` | `5` | Initial outbox retry backoff; backend dispatcher. | No |
| `OUTBOX_RETRY_MAX_SECONDS` | `300` | Maximum outbox retry backoff; backend dispatcher. | No |
| `OUTBOX_LEASE_SECONDS` | `120` | Outbox claim lease; backend dispatcher. Must exceed `OUTBOX_NETWORK_TIMEOUT_SECONDS`. | No |
| `OUTBOX_NETWORK_TIMEOUT_SECONDS` | `30` | Maximum individual outbox network operation; backend dispatcher. | No |
| `OUTBOX_BATCH_SIZE` | `100` | Maximum outbox rows handled per dispatch run; backend dispatcher. | No |
| `OUTBOX_DISPATCH_CONCURRENCY` | `8` | Maximum concurrent independent outbox side effects; backend dispatcher. | No |
| `RECOVERY_BATCH_SIZE` | `100` | Maximum stale records handled by a recovery run; backend worker. | No |
| `PROCESS_EVENT_RECONCILIATION_GRACE_SECONDS` | `600` | Minimum age of an unclaimed dispatched processing task before its existing outbox row can be re-armed; backend recovery task. | No |

These settings are passed to the API, worker, and Beat services by the
Compose `.env` file. The API and workers must use compatible values.

## F. Fluent Bit ingestion

Both variables are optional, have no configured default, and are consumed by
the backend. Leave both unset or empty to disable collector authentication;
configure both together to enable it.

| Variable | Purpose | Secret? |
|---|---|---|
| `FLUENT_BIT_INGEST_TOKEN` | Dedicated credential accepted only by event ingestion. The backend requires a token of at least 32 bytes. | Yes |
| `FLUENT_BIT_INGEST_USER_ID` | Existing Lighthouse user ID assigned server-side as the collector's event owner. Request bodies cannot choose this owner. | No |

Configuring only one value prevents the application from starting. See the
[Fluent Bit guide](../fluent-bit/README.md) for credential generation and
host-side setup.

## G. Frontend Vite variables

These values are optional, consumed by Vite, and embedded in the frontend
bundle at build time. They are browser-visible public URLs and must not contain
credentials, access tokens, or other secrets.

| Variable | Required / default | Purpose | Secret? |
|---|---|---|---|
| `VITE_API_BASE_URL` | Optional; `/api` | Lighthouse API base URL. | No; browser-visible. |
| `VITE_GRAFANA_URL` | Optional; `http://localhost:3000` | Grafana link used by the Observability page. | No; browser-visible. |
| `VITE_PROMETHEUS_URL` | Optional; `http://localhost:9090` | Prometheus link used by the Observability page. | No; browser-visible. |
| `VITE_KIBANA_URL` | Optional; `http://localhost:5601` | Kibana link used by the Observability page. | No; browser-visible. |

Set overrides in `frontend/.env` for Vite development or in the Vite build
environment. For the supplied frontend Dockerfile, which declares only the
`VITE_API_BASE_URL` build argument, see the build-time override notes in the
[frontend guide](../frontend/README.md). Service links open directly and do not
forward Lighthouse JWT credentials.

## H. Integration-test-only variables

These variables are read by `tests/test_event_pipeline_postgres.py`; they do
not configure the normal application runtime.

| Variable | Required / default | Purpose and validation | Secret? |
|---|---|---|---|
| `LIGHTHOUSE_TEST_POSTGRES_URL` | Required; no default. | Must connect to PostgreSQL database `lighthouse_stage3_review` as `lighthouse_user` on `127.0.0.1:5433`. The suite creates and drops a unique schema inside that database. | Yes; contains the database password. |
| `LIGHTHOUSE_TEST_REDIS_URL` | Optional; `redis://127.0.0.1:6379/15`. | Must use local Redis port `6379`, database `15`. Tests use database 15 and only their own queues/channels; they do not flush Redis. | Potentially, if credentials are included. |
| `LIGHTHOUSE_TEST_ELASTICSEARCH_URL` | Optional; `http://127.0.0.1:9200`. | Must address local Elasticsearch on port `9200`. The retry test uses a disposable `lighthouse-test-events-*` index and removes only that index. | Potentially, if credentials are included. |

The README's integration-test instructions provision the separate PostgreSQL
container, set these variables without echoing the database password, and give
the targeted and complete test commands. The suite does not use or delete the
normal Compose development database.
