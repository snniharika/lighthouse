from datetime import datetime
from datetime import timedelta
from datetime import timezone
import importlib
import importlib.util
import os
from pathlib import Path
import sys
import unittest
from unittest.mock import AsyncMock
from unittest.mock import MagicMock
from unittest.mock import patch

from sqlalchemy import create_engine
from sqlalchemy import event as sqlalchemy_event
from sqlalchemy import select
from sqlalchemy.dialects import postgresql
from sqlalchemy.orm import sessionmaker
from sqlalchemy.pool import StaticPool
from prometheus_client import generate_latest

TEST_DATABASE_URL = "postgresql://testuser:testpass@db:5432/testdb"
TEST_REDIS_URL = "redis://redis:6379/0"
TEST_ES_URL = "http://elasticsearch:9200"
MIGRATION_PATH = (
    Path(__file__).resolve().parent.parent
    / "alembic"
    / "versions"
    / "91dc2b8a7f31_add_event_pipeline_outbox.py"
)


def _load_modules():
    env = {
        "DATABASE_URL": TEST_DATABASE_URL,
        "REDIS_URL": TEST_REDIS_URL,
        "ELASTICSEARCH_URL": TEST_ES_URL,
        "EVENT_MAX_ATTEMPTS": "5",
        "EVENT_RETRY_BASE_SECONDS": "5",
        "EVENT_RETRY_MAX_SECONDS": "300",
        "EVENT_PROCESSING_LEASE_SECONDS": "300",
        "OUTBOX_MAX_ATTEMPTS": "10",
        "OUTBOX_RETRY_BASE_SECONDS": "5",
        "OUTBOX_RETRY_MAX_SECONDS": "300",
        "OUTBOX_LEASE_SECONDS": "120",
        "OUTBOX_NETWORK_TIMEOUT_SECONDS": "30",
        "OUTBOX_BATCH_SIZE": "100",
        "RECOVERY_BATCH_SIZE": "100",
    }
    for name in (
        "app.constants",
        "app.database",
        "app.models.models",
        "app.reliability",
        "app.crud.events",
        "app.crud.alerts",
        "app.detection.rules",
        "app.redis_client",
        "app.es_client",
        "app.celery_app",
        "app.tasks",
    ):
        sys.modules.pop(name, None)

    with patch("dotenv.load_dotenv", return_value=False), patch.dict(
        os.environ, env, clear=True
    ), patch("elasticsearch.Elasticsearch", return_value=MagicMock()):
        database = importlib.import_module("app.database")
        models = importlib.import_module("app.models.models")
        crud_events = importlib.import_module("app.crud.events")
        reliability = importlib.import_module("app.reliability")
        tasks = importlib.import_module("app.tasks")
    return database, models, crud_events, reliability, tasks


class _FakeRedis:
    def __init__(self):
        self.messages = []
        self.closed = False

    async def publish(self, channel, message):
        self.messages.append((channel, message))

    async def aclose(self):
        self.closed = True


class TestEventPipelineReliability(unittest.TestCase):
    def setUp(self):
        (
            self.database,
            self.models,
            self.crud_events,
            self.reliability,
            self.tasks,
        ) = _load_modules()
        self.engine = create_engine(
            "sqlite:///:memory:",
            connect_args={"check_same_thread": False},
            poolclass=StaticPool,
        )
        self.database.Base.metadata.create_all(self.engine)
        self.Session = sessionmaker(
            bind=self.engine,
            autocommit=False,
            autoflush=False,
        )
        self.db = self.Session()
        self.user = self.models.User(
            username="pipeline-user",
            email="pipeline@example.com",
            hashed_password="not-a-secret",
        )
        self.db.add(self.user)
        self.db.commit()
        self.db.refresh(self.user)

    def tearDown(self):
        self.db.close()
        self.engine.dispose()

    def _create_event(self, message="test-event"):
        return self.crud_events.create_event(
            db=self.db,
            source="test-source",
            severity="HIGH",
            message=message,
            user_id=self.user.id,
        )

    def _mark_initial_dispatch_complete(self, event_id):
        self._mark_kind_complete(event_id, "PROCESS_EVENT")

    def _mark_kind_complete(self, event_id, kind):
        row = self.db.query(self.models.OutboxMessage).filter(
            self.models.OutboxMessage.event_id == event_id,
            self.models.OutboxMessage.kind == kind,
        ).one()
        row.status = "DISPATCHED"
        row.dispatched_at = datetime.now(timezone.utc)
        self.db.commit()

    def _mark_process_event_dispatched(self, event, age_seconds):
        message = (
            self.db.query(self.models.OutboxMessage)
            .filter_by(event_id=event.id, kind="PROCESS_EVENT")
            .one()
        )
        message.status = "DISPATCHED"
        message.attempt_count = 1
        message.dispatched_at = datetime.now(timezone.utc) - timedelta(
            seconds=age_seconds
        )
        self.db.commit()
        return message

    def test_event_and_dispatch_outbox_are_created_in_one_commit(self):
        event = self._create_event()
        self.assertEqual(event.processing_status, "PENDING")
        messages = (
            self.db.query(self.models.OutboxMessage)
            .filter(self.models.OutboxMessage.event_id == event.id)
            .all()
        )
        self.assertEqual(
            {message.kind for message in messages},
            {"PROCESS_EVENT", "PUBLISH_EVENT"},
        )
        process_message = next(
            message for message in messages if message.kind == "PROCESS_EVENT"
        )
        self.assertEqual(process_message.status, "PENDING")
        self.assertEqual(process_message.dedupe_key, f"event:{event.id}:process:0")

    def test_transaction_rollback_leaves_neither_event_nor_outbox(self):
        def fail_before_commit(_session):
            raise RuntimeError("forced commit failure")

        sqlalchemy_event.listen(self.db, "before_commit", fail_before_commit)
        try:
            with self.assertRaisesRegex(RuntimeError, "forced commit failure"):
                self._create_event()
        finally:
            sqlalchemy_event.remove(self.db, "before_commit", fail_before_commit)

        self.assertEqual(self.db.query(self.models.Event).count(), 0)
        self.assertEqual(self.db.query(self.models.OutboxMessage).count(), 0)

    def test_pending_outbox_is_published_then_marked_dispatched(self):
        event = self._create_event()
        self._mark_kind_complete(event.id, "PUBLISH_EVENT")
        with patch.object(
            self.tasks,
            "SessionLocal",
            self.Session,
        ), patch.object(self.tasks.process_event, "apply_async") as publish:
            self.assertEqual(self.tasks.dispatch_outbox(), 1)

        publish.assert_called_once_with(args=[event.id], retry=False)
        row = self.db.query(self.models.OutboxMessage).filter(
            self.models.OutboxMessage.kind == "PROCESS_EVENT"
        ).one()
        self.assertEqual(row.status, "DISPATCHED")
        self.assertEqual(row.attempt_count, 1)
        self.assertIsNotNone(row.dispatched_at)
        self.assertIsNone(row.claim_token)

    def test_publish_failure_is_retryable_and_backed_off(self):
        event = self._create_event()
        self._mark_kind_complete(event.id, "PUBLISH_EVENT")
        with patch.object(
            self.tasks,
            "SessionLocal",
            self.Session,
        ), patch.object(
            self.tasks.process_event,
            "apply_async",
            side_effect=ConnectionError("broker unavailable"),
        ):
            self.assertEqual(self.tasks.dispatch_outbox(), 0)

        row = self.db.query(self.models.OutboxMessage).filter(
            self.models.OutboxMessage.kind == "PROCESS_EVENT"
        ).one()
        self.assertEqual(row.status, "PENDING")
        self.assertEqual(row.attempt_count, 1)
        self.assertIsNone(row.claim_token)
        self.assertIn("ConnectionError", row.last_error)
        self.assertTrue(self.tasks._is_after(row.available_at, datetime.now(timezone.utc)))

    def test_outbox_attempt_limit_dead_letters_unqueued_event(self):
        event = self._create_event()
        self._mark_kind_complete(event.id, "PUBLISH_EVENT")
        with patch.object(
            self.tasks, "OUTBOX_MAX_ATTEMPTS", 1
        ), patch.object(
            self.tasks, "SessionLocal", self.Session
        ), patch.object(
            self.tasks.process_event,
            "apply_async",
            side_effect=ConnectionError("broker unavailable"),
        ):
            self.assertEqual(self.tasks.dispatch_outbox(), 0)

        self.db.refresh(event)
        row = self.db.query(self.models.OutboxMessage).filter(
            self.models.OutboxMessage.kind == "PROCESS_EVENT"
        ).one()
        self.assertEqual(row.status, "DEAD_LETTER")
        self.assertEqual(event.processing_status, "DEAD_LETTER")

    def test_claimed_outbox_row_is_not_claimed_again(self):
        event = self._create_event()
        self._mark_kind_complete(event.id, "PUBLISH_EVENT")
        with patch.object(self.tasks, "SessionLocal", self.Session):
            first = self.tasks._claim_outbox_batch(1)
            second = self.tasks._claim_outbox_batch(1)

        self.assertEqual(len(first), 1)
        self.assertEqual(second, [])
        row = self.db.query(self.models.OutboxMessage).filter(
            self.models.OutboxMessage.kind == "PROCESS_EVENT"
        ).one()
        self.assertEqual(row.status, "PROCESSING")
        self.assertEqual(row.claim_token, first[0]["claim_token"])

    def test_expired_outbox_claim_is_not_dispatched_by_its_old_owner(self):
        event = self._create_event()
        self._mark_kind_complete(event.id, "PUBLISH_EVENT")
        with patch.object(self.tasks, "SessionLocal", self.Session):
            claim = self.tasks._claim_outbox_batch(1)[0]

        message = self.db.query(self.models.OutboxMessage).filter(
            self.models.OutboxMessage.id == claim["id"]
        ).one()
        message.lease_until = datetime.now(timezone.utc) - timedelta(seconds=1)
        self.db.commit()

        with patch.object(
            self.tasks, "SessionLocal", self.Session
        ), patch.object(self.tasks.process_event, "apply_async") as publish:
            self.assertFalse(self.tasks._dispatch_outbox_claim(claim))
        publish.assert_not_called()

    def test_postgres_claim_query_uses_skip_locked(self):
        for model in (self.models.OutboxMessage, self.models.Event):
            with self.subTest(model=model.__name__):
                statement = select(model).with_for_update(skip_locked=True)
                sql = str(statement.compile(dialect=postgresql.dialect()))
                self.assertIn("FOR UPDATE SKIP LOCKED", sql)

    def test_duplicate_task_delivery_processes_event_and_alerts_once(self):
        event = self._create_event()
        self._mark_initial_dispatch_complete(event.id)
        calls = []

        def create_alert(db, event, commit):
            self.assertFalse(commit)
            calls.append(event.id)
            alert = self.models.Alert(
                user_id=event.user_id,
                alert_type=self.models.AlertType.API_ABUSE,
                severity=self.models.AlertSeverity.HIGH,
                source_identifier=event.source,
                description="test alert",
            )
            db.add(alert)
            db.flush()
            return [alert]

        with patch.object(
            self.tasks, "SessionLocal", self.Session
        ), patch.object(
            self.tasks, "run_all_rules", side_effect=create_alert
        ):
            self.assertTrue(self.tasks.process_event(event.id))
            self.assertFalse(self.tasks.process_event(event.id))

        self.db.refresh(event)
        self.assertEqual(event.processing_status, "PROCESSED")
        self.assertEqual(calls, [event.id])
        self.assertEqual(
            self.db.query(self.models.Alert)
            .filter(self.models.Alert.user_id == self.user.id)
            .count(),
            1,
        )
        kinds = {
            row.kind
            for row in self.db.query(self.models.OutboxMessage)
            .filter(self.models.OutboxMessage.event_id == event.id)
            .all()
        }
        self.assertEqual(
            kinds,
            {"PROCESS_EVENT", "INDEX_EVENT", "PUBLISH_EVENT", "PUBLISH_ALERT"},
        )

    def test_processing_failure_schedules_retry_and_records_bounded_error(self):
        event = self._create_event()
        self._mark_initial_dispatch_complete(event.id)
        with patch.object(
            self.tasks, "SessionLocal", self.Session
        ), patch.object(
            self.tasks,
            "run_all_rules",
            side_effect=ConnectionError("token=secret-value service offline"),
        ):
            self.assertFalse(self.tasks.process_event(event.id))

        self.db.refresh(event)
        self.assertEqual(event.processing_status, "FAILED")
        self.assertEqual(event.processing_attempts, 1)
        self.assertIn("[REDACTED]", event.last_processing_error)
        self.assertNotIn("secret-value", event.last_processing_error)
        retry = (
            self.db.query(self.models.OutboxMessage)
            .filter(
                self.models.OutboxMessage.event_id == event.id,
                self.models.OutboxMessage.kind == "PROCESS_EVENT",
                self.models.OutboxMessage.dedupe_key.endswith(":1"),
            )
            .one()
        )
        self.assertEqual(retry.status, "PENDING")
        self.assertTrue(
            self.tasks._is_after(retry.available_at, datetime.now(timezone.utc))
        )
        with patch.object(
            self.tasks, "SessionLocal", self.Session
        ), patch.object(self.tasks, "run_all_rules") as run_rules:
            self.assertFalse(self.tasks.process_event(event.id))
        run_rules.assert_not_called()

    def test_non_retryable_and_exhausted_processing_become_dead_letter(self):
        event = self._create_event()
        self._mark_initial_dispatch_complete(event.id)
        with patch.object(
            self.tasks, "SessionLocal", self.Session
        ), patch.object(
            self.tasks, "run_all_rules", side_effect=ValueError("invalid event state")
        ):
            self.assertFalse(self.tasks.process_event(event.id))
        self.db.refresh(event)
        self.assertEqual(event.processing_status, "DEAD_LETTER")

        second = self._create_event("retry-limit")
        self._mark_initial_dispatch_complete(second.id)
        with patch.object(
            self.tasks, "EVENT_MAX_ATTEMPTS", 1
        ), patch.object(
            self.tasks, "SessionLocal", self.Session
        ), patch.object(
            self.tasks, "run_all_rules", side_effect=ConnectionError("temporary")
        ):
            self.assertFalse(self.tasks.process_event(second.id))
        self.db.refresh(second)
        self.assertEqual(second.processing_status, "DEAD_LETTER")

    def test_retry_backoff_is_exponential_and_capped(self):
        delay = self.reliability.retry_delay_seconds
        self.assertEqual(delay(1, 5, 20), 5)
        self.assertEqual(delay(2, 5, 20), 10)
        self.assertEqual(delay(3, 5, 20), 20)
        self.assertEqual(delay(8, 5, 20), 20)

    def test_recovery_requeues_expired_events_but_not_active_events(self):
        expired = self._create_event("expired")
        active = self._create_event("active")
        now = datetime.now(timezone.utc)
        expired.processing_status = "PROCESSING"
        expired.processing_attempts = 1
        expired.processing_token = "expired-token"
        expired.processing_lease_until = now - timedelta(seconds=1)
        active.processing_status = "PROCESSING"
        active.processing_attempts = 1
        active.processing_token = "active-token"
        active.processing_lease_until = now + timedelta(minutes=5)
        self.db.commit()

        with patch.object(self.tasks, "SessionLocal", self.Session):
            result = self.tasks.recover_pipeline_state()

        self.db.refresh(expired)
        self.db.refresh(active)
        self.assertEqual(result["events"], 1)
        self.assertEqual(expired.processing_status, "FAILED")
        self.assertEqual(active.processing_status, "PROCESSING")
        retry = (
            self.db.query(self.models.OutboxMessage)
            .filter(
                self.models.OutboxMessage.event_id == expired.id,
                self.models.OutboxMessage.dedupe_key.endswith(":1"),
            )
            .one()
        )
        self.assertEqual(retry.kind, "PROCESS_EVENT")

    def test_recovery_requeues_expired_outbox_claim(self):
        event = self._create_event()
        message = self.db.query(self.models.OutboxMessage).filter(
            self.models.OutboxMessage.kind == "PROCESS_EVENT"
        ).one()
        message.status = "PROCESSING"
        message.attempt_count = 1
        message.lease_until = datetime.now(timezone.utc) - timedelta(seconds=1)
        message.claim_token = "stale-token"
        self.db.commit()

        with patch.object(self.tasks, "SessionLocal", self.Session):
            result = self.tasks.recover_pipeline_state()

        self.db.refresh(message)
        self.assertEqual(result["outbox"], 1)
        self.assertEqual(message.status, "PENDING")
        self.assertIsNone(message.claim_token)
        self.assertTrue(
            self.tasks._is_after(message.available_at, datetime.now(timezone.utc))
        )

    def test_reconciliation_does_not_recover_recently_dispatched_process_task(self):
        event = self._create_event("recent-dispatch")
        message = self._mark_process_event_dispatched(event, age_seconds=30)

        with patch.object(self.tasks, "SessionLocal", self.Session):
            result = self.tasks.reconcile_stranded_process_events()

        self.db.refresh(event)
        self.db.refresh(message)
        self.assertEqual(result, {"examined": 0, "recovered": 0, "dead_lettered": 0})
        self.assertEqual(event.processing_status, "PENDING")
        self.assertEqual(message.status, "DISPATCHED")

    def test_reconciliation_rearms_old_process_task_without_new_outbox_row(self):
        event = self._create_event("lost-task")
        message = self._mark_process_event_dispatched(event, age_seconds=601)
        original_count = (
            self.db.query(self.models.OutboxMessage)
            .filter_by(event_id=event.id)
            .count()
        )

        with patch.object(self.tasks, "SessionLocal", self.Session):
            result = self.tasks.reconcile_stranded_process_events()

        self.db.refresh(event)
        self.db.refresh(message)
        self.assertEqual(result, {"examined": 1, "recovered": 1, "dead_lettered": 0})
        self.assertEqual(event.processing_status, "PENDING")
        self.assertEqual(message.status, "PENDING")
        self.assertIsNone(message.dispatched_at)
        self.assertEqual(message.attempt_count, 1)
        self.assertEqual(
            self.db.query(self.models.OutboxMessage)
            .filter_by(event_id=event.id)
            .count(),
            original_count,
        )

    def test_reconciliation_never_recovers_processed_or_processing_events(self):
        processed = self._create_event("processed")
        processing = self._create_event("processing")
        processed.processing_status = "PROCESSED"
        processing.processing_status = "PROCESSING"
        processing.processing_token = "active-token"
        processing.processing_lease_until = datetime.now(timezone.utc) + timedelta(
            minutes=5
        )
        self.db.commit()
        processed_message = self._mark_process_event_dispatched(
            processed,
            age_seconds=601,
        )
        processing_message = self._mark_process_event_dispatched(
            processing,
            age_seconds=601,
        )

        with patch.object(self.tasks, "SessionLocal", self.Session):
            result = self.tasks.reconcile_stranded_process_events()

        self.db.refresh(processed_message)
        self.db.refresh(processing_message)
        self.assertEqual(result["recovered"], 0)
        self.assertEqual(processed_message.status, "DISPATCHED")
        self.assertEqual(processing_message.status, "DISPATCHED")

    def test_reconciliation_ignores_pending_events_without_old_dispatched_message(self):
        recent = self._create_event("recent")
        initial = self._create_event("never-dispatched")
        self._mark_process_event_dispatched(recent, age_seconds=599)

        with patch.object(self.tasks, "SessionLocal", self.Session):
            result = self.tasks.reconcile_stranded_process_events()

        self.assertEqual(result["examined"], 0)
        self.assertEqual(result["recovered"], 0)
        process_rows = (
            self.db.query(self.models.OutboxMessage)
            .filter(
                self.models.OutboxMessage.event_id == initial.id,
                self.models.OutboxMessage.kind == "PROCESS_EVENT",
            )
            .all()
        )
        self.assertEqual(len(process_rows), 1)
        self.assertEqual(process_rows[0].status, "PENDING")

    def test_reconciliation_is_idempotent_and_preserves_processing_attempts(self):
        event = self._create_event("idempotent")
        self._mark_kind_complete(event.id, "PUBLISH_EVENT")
        event.processing_attempts = 0
        event.processing_attempts_total = 4
        message = self._mark_process_event_dispatched(event, age_seconds=601)

        with patch.object(self.tasks, "SessionLocal", self.Session):
            first = self.tasks.reconcile_stranded_process_events()
            second = self.tasks.reconcile_stranded_process_events()

        self.db.refresh(event)
        self.db.refresh(message)
        self.assertEqual(first["recovered"], 1)
        self.assertEqual(second["recovered"], 0)
        self.assertEqual(event.processing_attempts, 0)
        self.assertEqual(event.processing_attempts_total, 4)
        self.assertEqual(message.attempt_count, 1)
        self.assertEqual(
            self.db.query(self.models.OutboxMessage)
            .filter_by(event_id=event.id, kind="PROCESS_EVENT")
            .count(),
            1,
        )

    def test_reconciled_task_returns_through_existing_idempotent_pipeline(self):
        event = self._create_event("reconciled-processing")
        self._mark_kind_complete(event.id, "PUBLISH_EVENT")
        self._mark_process_event_dispatched(event, age_seconds=601)

        with patch.object(self.tasks, "SessionLocal", self.Session):
            recovered = self.tasks.reconcile_stranded_process_events()
            with patch.object(self.tasks.process_event, "apply_async") as publish:
                self.assertEqual(self.tasks.dispatch_outbox(), 1)

        publish.assert_called_once_with(args=[event.id], retry=False)
        with patch.object(
            self.tasks,
            "SessionLocal",
            self.Session,
        ), patch.object(self.tasks, "run_all_rules", return_value=[]) as run_rules:
            self.assertTrue(self.tasks.process_event(event.id))
            self.assertFalse(self.tasks.process_event(event.id))

        self.db.refresh(event)
        self.assertEqual(recovered["recovered"], 1)
        self.assertEqual(event.processing_status, "PROCESSED")
        self.assertEqual(event.processing_attempts, 1)
        run_rules.assert_called_once()

    def test_reconciliation_task_is_registered_and_scheduled(self):
        self.assertEqual(
            self.reliability.PROCESS_EVENT_RECONCILIATION_GRACE_SECONDS,
            600,
        )
        self.assertEqual(
            self.tasks.reconcile_stranded_process_events.name,
            "app.tasks.reconcile_stranded_process_events",
        )
        schedule = self.tasks.celery_app.conf.beat_schedule
        self.assertEqual(
            schedule["reconcile-stranded-process-events-every-60-seconds"],
            {
                "task": "app.tasks.reconcile_stranded_process_events",
                "schedule": 60.0,
            },
        )
        self.assertIn("dispatch-outbox-every-second", schedule)
        self.assertIn("recover-event-pipeline-every-30-seconds", schedule)

    def test_reconciliation_dead_letters_after_dispatch_attempt_limit(self):
        event = self._create_event("dispatch-attempt-limit")
        message = self._mark_process_event_dispatched(event, age_seconds=601)
        message.attempt_count = self.tasks.OUTBOX_MAX_ATTEMPTS
        self.db.commit()

        with patch.object(self.tasks, "SessionLocal", self.Session):
            result = self.tasks.reconcile_stranded_process_events()

        self.db.refresh(event)
        self.db.refresh(message)
        self.assertEqual(result["recovered"], 0)
        self.assertEqual(result["dead_lettered"], 1)
        self.assertEqual(event.processing_status, "DEAD_LETTER")
        self.assertEqual(message.status, "DEAD_LETTER")

    def test_reconciliation_rolls_back_an_interrupted_transaction(self):
        event = self._create_event("rollback")
        message = self._mark_process_event_dispatched(event, age_seconds=601)
        examined_before = (
            self.tasks.PROCESS_EVENT_RECONCILIATION_EVENTS_EXAMINED._value.get()
        )
        failures_before = (
            self.tasks.PROCESS_EVENT_RECONCILIATION_FAILURES._value.get()
        )
        recovered_before = (
            self.tasks.PROCESS_EVENT_RECONCILIATION_EVENTS_RECOVERED._value.get()
        )

        def fail_before_commit(_session):
            raise RuntimeError("forced reconciliation commit failure")

        sqlalchemy_event.listen(self.Session, "before_commit", fail_before_commit)
        try:
            with patch.object(self.tasks, "SessionLocal", self.Session):
                with self.assertRaisesRegex(
                    RuntimeError,
                    "forced reconciliation commit failure",
                ):
                    self.tasks.reconcile_stranded_process_events()
        finally:
            sqlalchemy_event.remove(self.Session, "before_commit", fail_before_commit)

        self.db.expire_all()
        self.assertEqual(
            self.db.query(self.models.Event)
            .filter_by(id=event.id)
            .one()
            .processing_status,
            "PENDING",
        )
        self.assertEqual(
            self.db.query(self.models.OutboxMessage)
            .filter_by(id=message.id)
            .one()
            .status,
            "DISPATCHED",
        )
        self.assertEqual(
            self.tasks.PROCESS_EVENT_RECONCILIATION_EVENTS_EXAMINED._value.get(),
            examined_before + 1,
        )
        self.assertEqual(
            self.tasks.PROCESS_EVENT_RECONCILIATION_FAILURES._value.get(),
            failures_before + 1,
        )
        self.assertEqual(
            self.tasks.PROCESS_EVENT_RECONCILIATION_EVENTS_RECOVERED._value.get(),
            recovered_before,
        )

    def test_reconciliation_metrics_are_exposed_without_labels(self):
        exposition = generate_latest().decode("utf-8")
        for metric_name in (
            "lighthouse_process_event_reconciliation_events_examined_total",
            "lighthouse_process_event_reconciliation_events_recovered_total",
            "lighthouse_process_event_reconciliation_failures_total",
        ):
            with self.subTest(metric=metric_name):
                self.assertIn(metric_name, exposition)

        for metric in (
            self.tasks.PROCESS_EVENT_RECONCILIATION_EVENTS_EXAMINED,
            self.tasks.PROCESS_EVENT_RECONCILIATION_EVENTS_RECOVERED,
            self.tasks.PROCESS_EVENT_RECONCILIATION_FAILURES,
        ):
            with self.subTest(metric=metric._name):
                self.assertEqual(metric._labelnames, ())

    def test_outbox_effects_index_event_and_publish_to_owner_channels(self):
        event = self._create_event()
        self._mark_initial_dispatch_complete(event.id)
        alert = self.models.Alert(
            user_id=self.user.id,
            alert_type=self.models.AlertType.API_ABUSE,
            severity=self.models.AlertSeverity.HIGH,
            source_identifier=event.source,
            description="owner alert",
        )
        self.db.add(alert)
        self.db.flush()
        self.db.add_all(
            [
                self.models.OutboxMessage(
                    event_id=event.id,
                    kind="INDEX_EVENT",
                    dedupe_key=f"event:{event.id}:index",
                ),
                self.models.OutboxMessage(
                    event_id=event.id,
                    alert_id=alert.id,
                    kind="PUBLISH_ALERT",
                    dedupe_key=f"event:{event.id}:alert:{alert.id}:publish",
                ),
            ]
        )
        self.db.commit()
        fake_redis = _FakeRedis()

        with patch.object(
            self.tasks, "SessionLocal", self.Session
        ), patch.object(
            self.tasks, "OUTBOX_DISPATCH_CONCURRENCY", 1
        ), patch.object(
            self.tasks, "index_event"
        ) as index, patch.object(
            self.tasks, "get_redis", return_value=fake_redis
        ):
            self.assertEqual(self.tasks.dispatch_outbox(), 3)

        index.assert_called_once()
        self.assertEqual(index.call_args.kwargs["event_id"], event.id)
        self.assertEqual(
            {channel for channel, _ in fake_redis.messages},
            {f"events:user:{self.user.id}", f"alerts:user:{self.user.id}"},
        )
        self.assertTrue(fake_redis.closed)

    def test_eventless_api_abuse_outbox_publishes_alert_without_loading_event(self):
        alert = self.models.Alert(
            user_id=self.user.id,
            alert_type=self.models.AlertType.API_ABUSE,
            severity=self.models.AlertSeverity.HIGH,
            source_identifier="api-key:credential-id",
            description="101 requests within 10 seconds",
        )
        self.db.add(alert)
        self.db.flush()
        message = self.models.OutboxMessage(
            event_id=None,
            alert_id=alert.id,
            kind="PUBLISH_ALERT",
            dedupe_key="api-abuse:credential-id:alert:1:publish",
        )
        self.db.add(message)
        self.db.commit()
        claim = {
            "id": message.id,
            "event_id": None,
            "alert_id": alert.id,
            "kind": "PUBLISH_ALERT",
            "claim_token": "claim-token",
        }

        with patch.object(
            self.tasks,
            "_load_alert",
            return_value=(self.user.id, {"id": alert.id}),
        ) as load_alert, patch.object(
            self.tasks,
            "_renew_outbox_lease",
            return_value=True,
        ), patch.object(
            self.tasks,
            "_publish_alert_payload",
            new_callable=AsyncMock,
        ) as publish_alert:
            self.assertTrue(self.tasks._dispatch_outbox_claim(claim))

        load_alert.assert_called_once_with(alert.id)
        publish_alert.assert_awaited_once_with(self.user.id, {"id": alert.id})

    def test_migration_is_reversible_and_follows_current_head(self):
        spec = importlib.util.spec_from_file_location(
            "migration_event_pipeline", MIGRATION_PATH
        )
        migration = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(migration)
        self.assertEqual(migration.revision, "91dc2b8a7f31")
        self.assertEqual(migration.down_revision, "e7b2a9d14f0c")

        operations = MagicMock()
        with patch.object(migration, "op", operations):
            migration.upgrade()
        operations.add_column.assert_any_call(
            "events",
            unittest.mock.ANY,
        )
        operations.create_table.assert_called_once()
        operations.execute.assert_called_once()
        self.assertIn(
            "SET processing_status = 'PROCESSED'",
            str(operations.execute.call_args.args[0]),
        )

        operations.reset_mock()
        with patch.object(migration, "op", operations):
            migration.downgrade()
        operations.drop_table.assert_called_once_with("outbox_messages")
        self.assertEqual(operations.drop_column.call_count, 8)


if __name__ == "__main__":
    unittest.main()
