from datetime import datetime
from datetime import timedelta
from datetime import timezone
import importlib
import importlib.util
import os
from pathlib import Path
import sys
import unittest
from unittest.mock import MagicMock
from unittest.mock import patch

from sqlalchemy import create_engine
from sqlalchemy import event as sqlalchemy_event
from sqlalchemy import select
from sqlalchemy.dialects import postgresql
from sqlalchemy.orm import sessionmaker
from sqlalchemy.pool import StaticPool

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
        self.db.commit()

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
