# Lighthouse architecture

## 1. System overview

Lighthouse accepts security events for authenticated users, stores them in
PostgreSQL, evaluates detection rules asynchronously, and creates alerts for
matching activity. Elasticsearch is a searchable projection of events.
Prometheus and Grafana monitor service and pipeline operation.

The database is the source of truth for users, events, alerts, event-processing
state, outbox-delivery state, and redrive audit records. Celery and Redis
transport work between services; Redis Pub/Sub provides live, ephemeral
notifications, not durable storage.

```mermaid
flowchart LR
    U[Authenticated API client or assigned Fluent Bit collector] --> API[FastAPI]
    API -->|event + PROCESS_EVENT + PUBLISH_EVENT| PG[(PostgreSQL)]
    BEAT[Celery Beat] -->|dispatch every second| DISP[Outbox dispatcher]
    PG --> DISP
    DISP -->|PROCESS_EVENT task| BROKER[(Redis / Celery broker)]
    BROKER --> WORKER[Celery worker]
    WORKER -->|claim, detect, alert, follow-on outbox| PG
    DISP -->|INDEX_EVENT| ES[(Elasticsearch)]
    DISP -->|PUBLISH_EVENT / PUBLISH_ALERT| PUBSUB[(Redis Pub/Sub)]
    PUBSUB --> WS[Authenticated user WebSockets]
    DISP -->|every 30 seconds| RECOVERY[Stale-lease recovery]
    RECOVERY --> PG
    ES --> SEARCH[User-scoped event search]
    PROM[Prometheus] -->|API and worker metrics| API
    PROM --> WORKER
    GRAF[Grafana] --> PROM
```

The diagram omits the separate five-minute alert-summary task, which groups
recent alerts by user and publishes summaries directly to user-specific Redis
channels.

## 2. Component responsibilities

| Component | Responsibility |
|---|---|
| FastAPI routers | Authentication, validated HTTP requests, event and alert APIs, readiness, WebSockets, admin operations, metrics |
| SQLAlchemy / PostgreSQL | Transactional records, ownership constraints, event/outbox state, leases, and redrive audit |
| Celery Beat | Schedules outbox dispatch every second, recovery every 30 seconds, and alert summaries every five minutes |
| Outbox dispatcher | Claims pending side effects, queues `PROCESS_EVENT`, indexes events, publishes user-specific Redis messages, records retry/completion |
| Celery worker | Claims events, runs detection rules, commits alerts and follow-on outbox work, updates processing state |
| Redis | Celery broker/result backend and ephemeral Pub/Sub transport |
| Elasticsearch / Kibana | Event search projection and interactive exploration; not the source of truth |
| Prometheus / Grafana | HTTP, worker, pipeline, backlog, retry, and failure observability |
| Flower | Celery task/worker monitoring UI |

## 3. Authentication and JWT validation

Registration creates a user with a bcrypt-hashed password. Login accepts
OAuth2 password-form fields and returns an access JWT. HTTP authentication
uses the `Authorization: Bearer` header. The existing
`verify_access_token()` implementation verifies the configured signing
algorithm, required expiration/issued-at/subject claims, access-token type,
time validity, and subject shape. The request dependency then loads the user
from PostgreSQL; a deleted account cannot continue using an otherwise valid
token.

Registration and login are public. Normal protected HTTP endpoints require a
valid bearer JWT or a user-owned API key. The health checks
(`/health/ready`, `/health/redis`) and metrics endpoint (`/metrics`) do not
require user authentication. Event ingestion also accepts the configured
collector credential described below.

API keys are provisioned and revoked through JWT-protected
`/auth/api-keys` endpoints. Keys have 256 bits of randomness, are returned
only once, and are stored as SHA-256 hashes. Key IDs identify credentials in
database records and alert source identifiers; plaintext keys and hashes are
not sent to Redis, logs, metrics, or normal API responses. API keys use the
existing bearer header and do not alter JWT verification or frontend login.

`POST /events/ingest` also accepts a dedicated
`X-Lighthouse-Ingestion-Token` credential when both
`FLUENT_BIT_INGEST_TOKEN` and `FLUENT_BIT_INGEST_USER_ID` are configured.
The token is compared in constant time and is never logged. This credential is
accepted only by ingestion; it cannot read events, alerts, or WebSockets.
Collector ownership is loaded from the server-configured user ID, not from the
event body. An absent pair disables collector authentication; configuring
only one value or a token shorter than 32 bytes prevents application startup.

Both WebSocket paths (`/ws/stream` and `/ws/alerts`) accept a normal access JWT
in the `Authorization: Bearer` header. Access JWTs are not accepted as
query-parameter credentials. The browser frontend instead obtains an opaque
ticket by making an authenticated `POST /auth/ws-ticket` request, then passes
the ticket as the WebSocket `ticket` query parameter. A ticket expires after
30 seconds and is consumed once from Redis; it is not an access JWT.

For either authentication path, Lighthouse confirms the current user in a
short-lived database session before subscribing to Redis. Missing, invalid,
expired, malformed, replayed, or deleted-user credentials are rejected before
the socket subscribes.

Only successfully authenticated API-key requests to protected HTTP routes
enter the API-abuse detector. JWT and collector traffic, invalid credentials,
health checks, metrics, and WebSocket connections are excluded.

## 3a. API request abuse detection

The detector observes real authenticated HTTP requests rather than event
records. A Redis sorted set is maintained per API-key ID; a Lua script uses
Redis server time, prunes timestamps at or before the 10-second cutoff, adds
the current request, and returns the atomic count. A second expiring Redis key
marks the active abuse episode. The 101st request strictly exceeds the
threshold of 100, crossing the threshold once per episode. Redis key names use
a SHA-256 digest of the non-secret credential ID, never the API key.

When a new episode crosses the threshold, Lighthouse creates one HIGH
`API_ABUSE` alert owned by the API key's user. The source identifier contains
the opaque key ID, and the description includes the observed count and window.
An unresolved-alert check is serialized with the existing PostgreSQL
transaction-scoped advisory-lock mechanism. The alert and its
`PUBLISH_ALERT` outbox row commit together; the event foreign key is nullable
only for this eventless alert publication. Existing event processing continues
to create event-backed outbox rows unchanged. After the Redis window drains
below 101, a later crossing can create another alert after the earlier alert
has been resolved.

Redis request counts and episode markers expire automatically. If Redis is
unavailable, authenticated requests continue and the detector logs a
sanitized warning; request counting and threshold detection are unavailable
until Redis recovers. This is intentionally fail-open and can miss abuse during
an outage. The Redis sorted set is bounded to the active 10-second request
history, with a short expiry margin.

Automated threshold, credential-isolation, revocation, sliding-window,
concurrency, JWT, and event-ingestion tests are in
`tests/test_api_abuse.py`. Run them with
`.venv/bin/python -m pytest -q tests/test_api_abuse.py`. The
`benchmarks/simulate_api_abuse.py` tool sends configurable authenticated
read-only `GET /events` traffic; set `LIGHTHOUSE_API_KEY` and optionally
`LIGHTHOUSE_API_BASE_URL`, then run
`.venv/bin/python benchmarks/simulate_api_abuse.py --requests 101 --window-seconds 10`.
It does not write or delete user data.

## 4. Tenant isolation

- Event list and detail queries use the authenticated user's ID. Detail lookup
  includes both event ID and owner ID and returns the same 404 for another
  user's event as for a nonexistent event.
- Elasticsearch searches include a `user_id` filter from the authenticated
  principal; a request parameter cannot choose another tenant.
- Alert list, statistics, lookup, and resolution use the authenticated user's
  ID. Legacy alerts with no owner are not exposed as a user's alerts.
- Detection rules scope their event history and generated alerts to the event
  owner. New alerts store `Alert.user_id`.
- Event and alert payloads are published on user-specific Redis channels.
  WebSocket subscriptions derive their channel from the authenticated user,
  never from client-supplied tenant identifiers.
- Alert-summary notifications are grouped by non-null alert owner and
  published on that owner's summary channel.

There are no global event or alert WebSocket subscriptions.

## 5. Event ingestion and PostgreSQL persistence

`POST /events/ingest` requires an authenticated user or the configured
collector credential and validates the payload against the event request
schema. A single event or a Fluent Bit JSON batch is accepted; the batch is
validated and persisted atomically. The API inserts each new event with
`PENDING` processing state, then inserts its `PROCESS_EVENT` and
`PUBLISH_EVENT` outbox rows in the same PostgreSQL transaction. The transaction
commits before the API returns `202 Accepted`. The API does not directly
publish the event to Redis or enqueue the processing task.

The event record contains its owner, source, severity, message, event timestamp,
optional JSON metadata, and optional per-owner ingestion idempotency key,
processing status, retry counters, next retry time, processing token/lease,
processed timestamp, and last sanitized processing error. Foreign keys and
constraints protect ownership and allowed processing states. Event reads and
searches remain user-scoped.

The Fluent Bit journal cursor is used as the idempotency key. A retried record
for the same configured user returns the existing event and does not add
duplicate outbox work. The unique index is scoped by `user_id`, so one user's
cursor cannot suppress another user's event. Producers without a stable key
retain the original at-least-once behavior.

## 6. Transactional outbox architecture

`outbox_messages` records durable intents keyed by unique deduplication keys.
The initial transaction creates:

- `PROCESS_EVENT` to enqueue event processing through Celery.
- `PUBLISH_EVENT` to publish the accepted event to its owner's event channel.

When processing succeeds, the worker commits its state change and alert
creation together with:

- `INDEX_EVENT` for the Elasticsearch projection.
- One `PUBLISH_ALERT` per newly created user-owned alert.

The outbox makes the intent to dispatch these operations durable. It does not
make the external systems part of the PostgreSQL transaction and does not
confirm that a WebSocket client received a message.

## 7. Celery dispatch and processing

Celery Beat schedules `dispatch_outbox` every second. The dispatcher claims
available `PENDING` rows in ordered batches using PostgreSQL
`FOR UPDATE SKIP LOCKED`, increments the attempt count, assigns a random claim
token, marks the row `PROCESSING`, and sets a lease. Independent side effects
are dispatched concurrently up to the configured bound. Before performing an
external operation, the dispatcher renews and validates the claim lease.

For `PROCESS_EVENT`, the dispatcher submits `process_event` to the Celery
broker; successful broker submission is the point at which that outbox row is
marked `DISPATCHED`. The event itself is not marked processed until a worker
claims it and completes the event transaction. This distinction matters:
outbox dispatch completion is not proof of task completion.

The worker claims the event under a PostgreSQL row lock. It sets
`PROCESSING`, increments per-claim and cumulative attempt counts, and records
a processing token and lease before running rules. A duplicate task that finds
an active claim, a completed event, or a dead-lettered event does not repeat
the processing.

## 8. Separate state machines and transitions

Event-processing state and outbox-delivery state are independent:

| State machine | States | Meaning |
|---|---|---|
| Event | `PENDING`, `PROCESSING`, `PROCESSED`, `FAILED`, `DEAD_LETTER` | Detection and event transaction lifecycle |
| Outbox message | `PENDING`, `PROCESSING`, `DISPATCHED`, `DEAD_LETTER` | Intent-to-side-effect dispatch lifecycle |

Typical event progression:

```mermaid
stateDiagram-v2
    [*] --> Pending
    Pending --> Processing: Worker claims event
    Processing --> Processed: Rules and transaction succeed
    Processing --> Failed: Retryable failure, attempts remain
    Failed --> Processing: Retry becomes available
    Processing --> DeadLetter: Permanent failure, attempts exhausted
    Failed --> DeadLetter: Attempts exhausted
```

Typical outbox progression:

```mermaid
stateDiagram-v2
    [*] --> PENDING
    PENDING --> PROCESSING: dispatcher claims
    PROCESSING --> DISPATCHED: queue submission or side effect succeeds
    PROCESSING --> PENDING: retryable failure / attempts remain
    PROCESSING --> DEAD_LETTER: permanent failure / attempts exhausted
    PROCESSING --> PENDING: expired lease / attempts remain
    PROCESSING --> DEAD_LETTER: expired lease / attempts exhausted
```

Event rules run inside the worker's database transaction. Successful rule
matches create alerts owned by the event user; the event becomes `PROCESSED`
and its indexing/alert-publication outbox rows commit atomically with those
alerts. Existing detection behavior is idempotent and only newly created
alerts are returned for publication.

## 9. Elasticsearch indexing and search

The outbox dispatcher loads the event from PostgreSQL and indexes it in
Elasticsearch using the stable event ID as the document ID. Repeating an
index operation targets the same document rather than creating another
document. PostgreSQL remains canonical; Elasticsearch can be unavailable or
temporarily stale while an outbox item is pending or retrying.

`GET /events/search` queries the Elasticsearch projection and includes the
authenticated user's ID in the search filter. Search results therefore do not
cross tenant boundaries, but only indexed events are searchable.

## 10. Redis Pub/Sub and WebSocket delivery

`PUBLISH_EVENT` and `PUBLISH_ALERT` outbox operations publish JSON payloads to
user-specific Redis channels. The alert publisher uses `alert.user_id`; event
publication uses the event owner ID. Redis clients are closed after each
publication. The WebSocket handler authenticates first, then subscribes to
only that user's channel. Pub/Sub subscription, listener tasks, WebSocket
connections, and Redis clients are closed/cancelled on disconnects and
exceptions.

Redis Pub/Sub is ephemeral: it has no message history, durable subscriber
acknowledgement, or replay for disconnected clients. The outbox retries a
failed publication attempt, and a crash after a successful publish but before
the outbox completion is committed can result in a duplicate publication.
Consumers that need deduplication can use the stable IDs in event/alert
payloads. This is not exactly-once delivery.

Every five minutes, a separate Celery Beat task queries recent non-null-owned
alerts, groups counts by user, and publishes each summary on a user-specific
summary channel. This summary task publishes directly to Redis rather than
through the transactional outbox; it is a periodic operational summary, not a
durable alert-delivery mechanism.

## 11. Retries, leases, and recovery

Retryable event failures set the event to `FAILED`, persist a sanitized error
and next-retry time, and add another `PROCESS_EVENT` outbox row. Exponential
backoff is bounded by the event retry configuration. Non-retryable failures or
exhausted attempts move the event to `DEAD_LETTER`.

Outbox failures use their own maximum attempts and bounded exponential
backoff. A retryable failure returns the message to `PENDING`; permanent
failures or exhausted attempts move it to `DEAD_LETTER`. Error text is
sanitized before persistence/logging.

Event and outbox claims use PostgreSQL leases and tokens so stale owners cannot
complete another worker's claim. Celery Beat runs pipeline recovery every 30
seconds. Recovery finds expired `PROCESSING` leases, clears stale claims, and
either makes the work retryable or dead-letters it when attempts are exhausted.
The worker prefetch multiplier is one. Compose gives workers a five-minute
graceful-stop period; recovery is the fallback after an unclean exit.

The outbox records successful `PROCESS_EVENT` broker submission as
`DISPATCHED`, not worker completion. Celery's default early acknowledgement
allows a worker to acknowledge a task before task execution. A worker crash
after acknowledgement but before `_claim_event_for_processing()` can therefore
lose the task while its event remains `PENDING` and the outbox message remains
`DISPATCHED`. The ordinary stale-event recovery cannot see it because the event
never acquired a processing lease.

A separate bounded reconciliation task runs every 60 seconds. It finds at most
`RECOVERY_BATCH_SIZE` events which are still `PENDING`, have no processing
token/lease or future retry time, and have a `DISPATCHED` `PROCESS_EVENT`
outbox row whose dispatch timestamp is older than
`PROCESS_EVENT_RECONCILIATION_GRACE_SECONDS` (default 600 seconds). The grace
period lets normal Celery queueing proceed; operators can adjust it for their
workload.

Reconciliation locks candidate event rows with `FOR UPDATE SKIP LOCKED`, then
locks a qualifying existing outbox row in the same transaction. Concurrent
reconciliation runs cannot recover the same event. If outbox dispatch attempts
remain, it resets that row to `PENDING`, clears its dispatched timestamp, and
makes it available immediately. It does not insert a new row or reuse a
deduplication key, change event attempt counters, or call processing directly.
If the existing outbox attempt count is exhausted, both the message and still
pending event are dead-lettered rather than rearmed indefinitely. The next
ordinary dispatcher pass republishes eligible work; if reconciliation crashes
before commit, the transaction rolls back and the row remains dispatched for a
later pass. If it crashes after commit, the durable `PENDING` outbox row is
picked up by the dispatcher.

This complements, rather than replaces, stale-lease recovery:

| Mechanism | Recovered state | Action |
|---|---|---|
| Stale event recovery | Event already `PROCESSING` with an expired event lease | Clear claim and schedule the normal event retry, or dead-letter at the attempt limit |
| Pending-task reconciliation | Event remains `PENDING` after its `PROCESS_EVENT` message is `DISPATCHED` longer than the grace period | Re-arm the same outbox row, or dead-letter both when dispatch attempts are exhausted |

## 12. Dead letters and administrator redrive

`GET /admin/dead-letters` and the event/outbox redrive endpoints require
`get_current_admin`; a normal authenticated user receives `403`. Inspection is
bounded and excludes event payloads and tenant identifiers. New registrations
are not administrators, and no public endpoint grants administrator status.
The repository has no seed command or self-service bootstrap endpoint; local
operators establish the first administrator through the trusted database
procedure documented in the root README.

Redrive is permitted only from dead-letter state. The operation records the
operator identity and previous attempt counts in `event_redrives` in the
database transaction that requeues the event or selected outbox work. The
unique redrive audit and state checks prevent a repeated request from silently
replaying already requeued work. Cumulative event-attempt tracking is retained
separately from the current processing-attempt counter.

## 13. Metrics and dashboards

The API exposes FastAPI HTTP metrics and pipeline metrics at `/metrics`.
Workers expose aggregate Prometheus metrics on internal port `8001`, scraped
over the Compose network. Metrics cover accepted/processed events, processing
latency, outbox dispatch, retries, recovery, dead letters, external dependency
failures, and API-key abuse detection. The unlabeled
`lighthouse_api_abuse_requests_observed_total`,
`lighthouse_api_abuse_threshold_violations_total`, and
`lighthouse_api_abuse_alerts_generated_total` counters report requests seen,
threshold crossings, and persisted alerts. They do not use credentials,
usernames, IPs, or other high-cardinality labels. Invalid or missing
event-ingestion credentials increment
the bounded `lighthouse_ingestion_auth_failures_total` counter. FastAPI's
request metrics also expose rejected and malformed HTTP requests without
recording payload values. Labels are bounded state or pipeline names and do not
contain user IDs, event IDs, or payloads. Database-backed outbox gauges are
unavailable when PostgreSQL cannot be queried.

Reconciliation exports bounded, unlabeled counters:
`lighthouse_process_event_reconciliation_events_examined_total`,
`lighthouse_process_event_reconciliation_events_recovered_total`, and
`lighthouse_process_event_reconciliation_failures_total`. The failure counter
counts failed reconciliation runs that roll back; examined counts qualifying
candidate events selected by a run, and recovered counts rows successfully
re-armed after commit.

Grafana provisions its Prometheus datasource and Lighthouse Event Pipeline
dashboard from `grafana/provisioning/` and `grafana/dashboards/`.
Prometheus scrapes only `api:8000/metrics` (`lighthouse-api`) and
`celery_worker:8001/metrics` (`lighthouse-celery-worker`), both at `/metrics`.
The worker endpoint is exposed only inside the Compose network. The supplied
dashboard is **Lighthouse Event Pipeline** with UID
`lighthouse-event-pipeline`; the Prometheus datasource UID is
`lighthouse-prometheus`.

These are API and worker application metrics. The current Prometheus
configuration does not independently scrape PostgreSQL, Redis, Elasticsearch,
Kibana, or host-level metrics. It does not configure independent health probes
for those services. Kibana's local endpoint and manual data-view setup are
documented in the [root README](../../README.md#kibana-discover).

## 14. Readiness and failure behavior

`GET /health/ready` checks PostgreSQL (`SELECT 1`), Redis (`PING`), and
Elasticsearch (`ping`). It returns `503` if any dependency is unavailable. It
does not check Celery worker liveness or prove that queued work is progressing.
`GET /health/redis` is a separate Redis connectivity check.

| Failure | Current behavior |
|---|---|
| PostgreSQL unavailable | API persistence/health checks fail; database-backed work cannot be claimed or recorded |
| Redis broker unavailable during task submission | Outbox dispatch fails and retries/dead-letters according to outbox policy |
| Redis Pub/Sub unavailable | Publication outbox retries; clients have no durable replay |
| Redis unavailable during API-abuse detection | Authenticated API-key requests continue; sanitized warnings are logged and abuse detection is temporarily unavailable |
| Elasticsearch unavailable | Index outbox retries; PostgreSQL event remains canonical |
| Worker fails after claiming an event | Event processing lease eventually expires and recovery retries/dead-letters |
| Dispatcher exits with a claimed outbox row | Outbox lease expiry is recovered and the operation is retried/dead-lettered |
| Broker task is lost before an event claim | Pending-task reconciliation re-arms the existing message after the grace period; exhausted dispatch attempts are dead-lettered |
| WebSocket client disconnects | Listener tasks are cancelled and Pub/Sub/Redis resources are closed |

## 15. Rate limiting

SlowAPI applies IP-based rate limiting to login (`5/minute`) and event
ingestion. The ingestion ceiling is controlled by the positive-integer
`EVENT_INGEST_RATE_LIMIT_PER_MINUTE` environment variable and defaults to
`120/minute`. Benchmark deployments can explicitly raise the value for their
controlled workload. This does not constitute per-user or distributed quota
management.

## 16. Design decisions and trade-offs

- **PostgreSQL as source of truth:** transactional ownership, event/alert
  integrity, outbox intents, state transitions, and audit history reside in
  one database. Elasticsearch is a rebuildable/search-oriented projection.
- **Transactional outbox:** commits event/alert state together with required
  dispatch intents, so API or worker process failure does not erase the
  database record of pending side effects. External operations remain outside
  the SQL transaction and may be repeated.
- **Separate event and outbox state:** successful Celery enqueue does not mean
  event rules completed; the two workflows have different leases, retries, and
  failure modes.
- **Leases plus row locks:** PostgreSQL arbitrates concurrent claims and
  permits recovery after the owning process stops. Lease duration and network
  timeout configuration must remain compatible.
- **Redis Pub/Sub for live updates:** simple and low-latency, but intentionally
  ephemeral and without consumer acknowledgement/replay. It is not the durable
  outbox or a substitute for reading events/alerts from their APIs.
- **Stable Elasticsearch IDs:** retries overwrite the same indexed document,
  while the SQL record remains authoritative.
- **Collector replay handling:** journal cursor keys suppress duplicate API
  submissions for a given event owner; downstream side effects still follow
  the outbox's documented retry and duplicate-delivery behavior.
- **Asynchronous processing:** event ingestion returns after the database
  transaction rather than waiting for detection, indexing, or client delivery.
- **Operational visibility:** metrics expose bounded aggregates without
  tenant or event identifiers; database-backed backlog gauges depend on the
  database being available.
- **Single-worker benchmark limitation:** the recorded sustained-load run
  showed backlog growth at an offered 50 events/s with one solo worker. Its
  result is not a capacity claim for other worker counts or hardware.

## 17. Related documentation

- [Project setup, API, and benchmark summary](../../README.md)
- [Environment-variable reference](../../docs/CONFIGURATION.md)
- [Fluent Bit Linux authentication log integration](../../fluent-bit/README.md)
- [Stage 4 baseline](../../benchmarks/results/stage4_baseline.md)
- [Stage 5 burst benchmark](../../benchmarks/results/stage5_burst_10000.md)
- [Stage 5 sustained-load benchmark](../../benchmarks/results/stage5_sustained_load.md)
- [Performance comparison and methodology notes](../../benchmarks/results/performance_comparison.md)
