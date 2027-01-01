import logging
import os

from celery.signals import task_failure
from celery.signals import worker_ready
from prometheus_client import CollectorRegistry
from prometheus_client import Counter
from prometheus_client import Histogram
from prometheus_client import REGISTRY
from prometheus_client import multiprocess
from prometheus_client import start_http_server
from prometheus_client.core import GaugeMetricFamily


logger = logging.getLogger(__name__)

EVENTS_ACCEPTED = Counter(
    "lighthouse_events_accepted_total",
    "Event records accepted by ingestion, including idempotent replays.",
)
INGESTION_AUTH_FAILURES = Counter(
    "lighthouse_ingestion_auth_failures_total",
    "Invalid or missing credentials rejected by event ingestion.",
)
API_ABUSE_REQUESTS = Counter(
    "lighthouse_api_abuse_requests_observed_total",
    "Authenticated API-key requests observed by the abuse detector.",
)
API_ABUSE_THRESHOLD_VIOLATIONS = Counter(
    "lighthouse_api_abuse_threshold_violations_total",
    "API-key request bursts that crossed the abuse threshold.",
)
API_ABUSE_ALERTS_GENERATED = Counter(
    "lighthouse_api_abuse_alerts_generated_total",
    "API abuse alerts successfully persisted.",
)
EVENTS_PROCESSED = Counter(
    "lighthouse_events_processed_total",
    "Events successfully processed.",
)
EVENTS_FAILED = Counter(
    "lighthouse_events_failed_total",
    "Event processing attempts that failed.",
)
EVENTS_DEAD_LETTERED = Counter(
    "lighthouse_events_dead_lettered_total",
    "Events moved to the dead-letter state.",
)
EVENT_PROCESSING_DURATION = Histogram(
    "lighthouse_event_processing_duration_seconds",
    "Duration of successful event processing.",
    buckets=(0.005, 0.01, 0.025, 0.05, 0.1, 0.25, 0.5, 1, 2.5, 5, 10, 30),
)
OUTBOX_DISPATCHED = Counter(
    "lighthouse_outbox_dispatched_total",
    "Outbox messages successfully dispatched.",
)
OUTBOX_DISPATCH_FAILURES = Counter(
    "lighthouse_outbox_dispatch_failures_total",
    "Outbox dispatch attempts that failed.",
)
OUTBOX_DEAD_LETTERED = Counter(
    "lighthouse_outbox_dead_lettered_total",
    "Outbox messages moved to the dead-letter state.",
)
OUTBOX_DISPATCH_DURATION = Histogram(
    "lighthouse_outbox_dispatch_duration_seconds",
    "Time spent performing an outbox side effect.",
    buckets=(0.005, 0.01, 0.025, 0.05, 0.1, 0.25, 0.5, 1, 2.5, 5, 10, 30),
)
RETRY_ATTEMPTS = Counter(
    "lighthouse_retry_attempts_total",
    "Scheduled retry attempts by pipeline.",
    ["pipeline"],
)
RECOVERY_OPERATIONS = Counter(
    "lighthouse_recovery_operations_total",
    "Expired event and outbox leases recovered.",
    ["resource"],
)
PROCESS_EVENT_RECONCILIATION_EVENTS_EXAMINED = Counter(
    "lighthouse_process_event_reconciliation_events_examined_total",
    "Pending events examined for lost PROCESS_EVENT task handoffs.",
)
PROCESS_EVENT_RECONCILIATION_EVENTS_RECOVERED = Counter(
    "lighthouse_process_event_reconciliation_events_recovered_total",
    "Pending events recovered by re-arming their PROCESS_EVENT outbox message.",
)
PROCESS_EVENT_RECONCILIATION_FAILURES = Counter(
    "lighthouse_process_event_reconciliation_failures_total",
    "Reconciliation runs that failed and rolled back.",
)
CELERY_TASK_FAILURES = Counter(
    "lighthouse_celery_task_failures_total",
    "Celery tasks that raised an uncaught exception.",
)
ELASTICSEARCH_INDEX_FAILURES = Counter(
    "lighthouse_elasticsearch_index_failures_total",
    "Elasticsearch indexing attempts that failed.",
)
REDIS_PUBLICATION_FAILURES = Counter(
    "lighthouse_redis_publication_failures_total",
    "Redis publication attempts that failed.",
)
METRICS_COLLECTION_FAILURES = Counter(
    "lighthouse_metrics_collection_failures_total",
    "Failures while collecting database-backed pipeline metrics.",
)


class OutboxStatusCollector:
    _statuses = ("PENDING", "PROCESSING", "DISPATCHED", "DEAD_LETTER")

    def describe(self):
        yield GaugeMetricFamily(
            "lighthouse_outbox_messages",
            "Current outbox message counts by state.",
            labels=["status"],
        )

    def collect(self):
        from sqlalchemy import func

        from app.database import SessionLocal
        from app.models.models import OutboxMessage

        db = None
        try:
            db = SessionLocal()
            counts = dict(
                db.query(OutboxMessage.status, func.count(OutboxMessage.id))
                .group_by(OutboxMessage.status)
                .all()
            )
        except Exception as exc:
            from app.reliability import safe_error_message

            METRICS_COLLECTION_FAILURES.inc()
            logger.error(
                "Could not collect outbox state metrics error=%s",
                safe_error_message(exc),
            )
            return
        finally:
            if db is not None:
                db.close()

        metric = GaugeMetricFamily(
            "lighthouse_outbox_messages",
            "Current outbox message counts by state.",
            labels=["status"],
        )
        for state in self._statuses:
            metric.add_metric([state.lower()], counts.get(state, 0))
        yield metric


_api_collector_registered = False


def register_api_metrics():
    global _api_collector_registered
    if not _api_collector_registered:
        REGISTRY.register(OutboxStatusCollector())
        _api_collector_registered = True

_worker_metrics_server = None


def _record_celery_task_failure(**_kwargs):
    CELERY_TASK_FAILURES.inc()


def _start_worker_metrics_server(**_kwargs):
    global _worker_metrics_server
    if _worker_metrics_server is not None:
        return
    if not os.getenv("PROMETHEUS_MULTIPROC_DIR"):
        return

    registry = CollectorRegistry()
    multiprocess.MultiProcessCollector(registry)
    port = int(os.getenv("PROMETHEUS_WORKER_PORT", "8001"))
    _worker_metrics_server = start_http_server(port, registry=registry)


task_failure.connect(
    _record_celery_task_failure,
    weak=False,
    dispatch_uid="lighthouse.pipeline.task_failure",
)
worker_ready.connect(
    _start_worker_metrics_server,
    weak=False,
    dispatch_uid="lighthouse.pipeline.worker_metrics",
)
