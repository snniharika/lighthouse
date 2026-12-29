import importlib
import os
import sys
import threading
import unittest
from concurrent.futures import ThreadPoolExecutor
from unittest.mock import MagicMock
from unittest.mock import patch
from uuid import uuid4

from sqlalchemy import create_engine
from sqlalchemy import text
from sqlalchemy.engine import make_url
from sqlalchemy.orm import sessionmaker


class TestEventPipelinePostgresConcurrency(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        url = os.getenv("LIGHTHOUSE_TEST_POSTGRES_URL")
        if not url:
            raise unittest.SkipTest(
                "Set LIGHTHOUSE_TEST_POSTGRES_URL to a disposable PostgreSQL database"
            )

        parsed_url = make_url(url)
        if (
            parsed_url.get_backend_name() != "postgresql"
            or parsed_url.database != "lighthouse_stage3_review"
            or parsed_url.host not in ("localhost", "127.0.0.1")
        ):
            raise RuntimeError(
                "PostgreSQL integration tests require the local "
                "lighthouse_stage3_review database"
            )

        cls.schema = f"stage3_review_{uuid4().hex}"
        cls.admin_engine = create_engine(url)
        with cls.admin_engine.begin() as connection:
            connection.execute(text(f'CREATE SCHEMA "{cls.schema}"'))

        cls.engine = create_engine(
            url,
            connect_args={"options": f"-csearch_path={cls.schema}"},
        )

        env = {
            "DATABASE_URL": url,
            "REDIS_URL": "redis://127.0.0.1:6379/15",
            "ELASTICSEARCH_URL": "http://127.0.0.1:9200",
            "EVENT_MAX_ATTEMPTS": "5",
            "EVENT_RETRY_BASE_SECONDS": "1",
            "EVENT_RETRY_MAX_SECONDS": "30",
            "EVENT_PROCESSING_LEASE_SECONDS": "300",
            "OUTBOX_MAX_ATTEMPTS": "5",
            "OUTBOX_RETRY_BASE_SECONDS": "1",
            "OUTBOX_RETRY_MAX_SECONDS": "30",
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
            cls.database = importlib.import_module("app.database")
            cls.models = importlib.import_module("app.models.models")
            cls.crud_events = importlib.import_module("app.crud.events")
            cls.tasks = importlib.import_module("app.tasks")

        cls.models.Base.metadata.create_all(cls.engine)
        cls.Session = sessionmaker(bind=cls.engine, autoflush=False)

    @classmethod
    def tearDownClass(cls):
        if hasattr(cls, "engine"):
            cls.models.Base.metadata.drop_all(cls.engine)
            cls.engine.dispose()
        if hasattr(cls, "admin_engine"):
            with cls.admin_engine.begin() as connection:
                connection.execute(text(f'DROP SCHEMA "{cls.schema}" CASCADE'))
            cls.admin_engine.dispose()
        if hasattr(cls, "database"):
            cls.database.engine.dispose()

    def setUp(self):
        self.db = self.Session()
        self.user = self.models.User(
            username=f"pg-user-{uuid4().hex[:12]}",
            email=f"{uuid4().hex}@example.test",
            hashed_password="integration-test-only",
        )
        self.db.add(self.user)
        self.db.commit()
        self.db.refresh(self.user)

    def tearDown(self):
        self.db.close()

    def _create_event(self):
        return self.crud_events.create_event(
            self.db,
            source="pg-concurrency-test",
            severity="HIGH",
            message="test event",
            user_id=self.user.id,
        )

    def _mark_outbox_dispatched(self, event_id, kind):
        row = self.db.query(self.models.OutboxMessage).filter_by(
            event_id=event_id,
            kind=kind,
        ).one()
        row.status = "DISPATCHED"
        self.db.commit()

    def test_two_dispatchers_never_claim_the_same_pending_row(self):
        event = self._create_event()
        self._mark_outbox_dispatched(event.id, "PUBLISH_EVENT")
        barrier = threading.Barrier(2)

        def claim():
            barrier.wait(timeout=10)
            return self.tasks._claim_outbox_batch(1)

        with patch.object(
            self.tasks, "SessionLocal", self.Session
        ), ThreadPoolExecutor(max_workers=2) as executor:
            first, second = list(executor.map(lambda _: claim(), range(2)))

        self.assertEqual(len(first) + len(second), 1)
        claimed = (first or second)[0]
        self.assertEqual(claimed["event_id"], event.id)
        message = self.db.query(self.models.OutboxMessage).filter_by(
            id=claimed["id"]
        ).one()
        self.assertEqual(message.status, "PROCESSING")
        self.assertEqual(message.claim_token, claimed["claim_token"])

    def test_two_workers_process_event_and_alerts_only_once(self):
        event = self._create_event()
        self._mark_outbox_dispatched(event.id, "PROCESS_EVENT")
        self._mark_outbox_dispatched(event.id, "PUBLISH_EVENT")

        entered_rules = threading.Event()
        release_rules = threading.Event()
        calls = []

        def run_rules(db, event, commit):
            self.assertFalse(commit)
            calls.append(event.id)
            entered_rules.set()
            if not release_rules.wait(timeout=10):
                raise TimeoutError("test did not release event processor")
            alert = self.models.Alert(
                user_id=event.user_id,
                alert_type=self.models.AlertType.API_ABUSE,
                severity=self.models.AlertSeverity.HIGH,
                source_identifier=event.source,
                description="integration test alert",
            )
            db.add(alert)
            db.flush()
            return [alert]

        with patch.object(
            self.tasks, "SessionLocal", self.Session
        ), patch.object(
            self.tasks, "run_all_rules", side_effect=run_rules
        ), ThreadPoolExecutor(max_workers=2) as executor:
            first = executor.submit(self.tasks.process_event, event.id)
            self.assertTrue(entered_rules.wait(timeout=10))
            second = executor.submit(self.tasks.process_event, event.id)
            self.assertFalse(second.result(timeout=10))
            release_rules.set()
            self.assertTrue(first.result(timeout=10))

        self.db.refresh(event)
        self.assertEqual(event.processing_status, "PROCESSED")
        self.assertEqual(calls, [event.id])
        self.assertEqual(
            self.db.query(self.models.Alert)
            .filter_by(user_id=self.user.id)
            .count(),
            1,
        )
        self.assertEqual(
            self.db.query(self.models.OutboxMessage)
            .filter_by(event_id=event.id, kind="PUBLISH_ALERT")
            .count(),
            1,
        )


if __name__ == "__main__":
    unittest.main()
