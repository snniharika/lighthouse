import asyncio
import importlib
import json
import multiprocessing
import os
import socket
import subprocess
import sys
import tempfile
import threading
import time
import unittest
from urllib.request import urlopen
from concurrent.futures import ThreadPoolExecutor
from urllib.parse import urlsplit
from sqlalchemy import delete
from datetime import datetime
from datetime import timedelta
from datetime import timezone
from unittest.mock import patch
from uuid import uuid4

from sqlalchemy import create_engine
from sqlalchemy import event as sqlalchemy_event
from sqlalchemy import func
from sqlalchemy import text
from sqlalchemy.engine import make_url
from sqlalchemy.orm import sessionmaker


TEST_REDIS_URL = os.getenv(
    "LIGHTHOUSE_TEST_REDIS_URL",
    "redis://127.0.0.1:6379/15",
)
TEST_ES_URL = os.getenv(
    "LIGHTHOUSE_TEST_ELASTICSEARCH_URL",
    "http://127.0.0.1:9200",
)


class TestEventPipelinePostgresConcurrency(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        url = os.getenv("LIGHTHOUSE_TEST_POSTGRES_URL")
        if not url:
            raise RuntimeError(
                "LIGHTHOUSE_TEST_POSTGRES_URL is required; see the PostgreSQL "
                "event-pipeline test instructions in README.md"
            )

        parsed_url = make_url(url)
        if (
            parsed_url.get_backend_name() != "postgresql"
            or parsed_url.database != "lighthouse_stage3_review"
            or parsed_url.host not in ("localhost", "127.0.0.1")
            or parsed_url.port != 5433
            or parsed_url.username != "lighthouse_user"
        ):
            raise RuntimeError(
                "PostgreSQL integration tests require the local "
                "lighthouse_user connection to lighthouse_stage3_review on port 5433"
            )

        cls._validate_redis_url()
        cls._validate_elasticsearch_url()

        cls.schema = f"stage3_review_{uuid4().hex}"
        cls.admin_engine = create_engine(url)
        with cls.admin_engine.begin() as connection:
            connection.execute(text(f'CREATE SCHEMA "{cls.schema}"'))

        schema_database_url = make_url(url).update_query_dict(
            {"options": f"-csearch_path={cls.schema}"}
        ).render_as_string(hide_password=False)
        cls.engine = create_engine(schema_database_url)

        env = {
            "DATABASE_URL": schema_database_url,
            "REDIS_URL": TEST_REDIS_URL,
            "ELASTICSEARCH_URL": TEST_ES_URL,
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
            "PROCESS_EVENT_RECONCILIATION_GRACE_SECONDS": "600",
        }
        for name in (
            "app.constants",
            "app.database",
            "app.models.models",
            "app.reliability",
            "app.api_abuse",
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
        ):
            cls.database = importlib.import_module("app.database")
            cls.models = importlib.import_module("app.models.models")
            cls.crud_events = importlib.import_module("app.crud.events")
            cls.tasks = importlib.import_module("app.tasks")
            cls.api_abuse = importlib.import_module("app.api_abuse")

        cls.models.Base.metadata.create_all(cls.engine)
        cls.Session = sessionmaker(bind=cls.engine, autoflush=False)
        with cls.database.engine.connect() as connection:
            current_schema = connection.execute(
                text("SELECT current_schema()")
            ).scalar_one()
        if current_schema != cls.schema:
            raise RuntimeError("PostgreSQL integration engine is not using its isolated schema")

    @staticmethod
    def _validate_redis_url():
        try:
            redis_url = urlsplit(TEST_REDIS_URL)
            valid = (
                redis_url.scheme == "redis"
                and redis_url.hostname in ("localhost", "127.0.0.1")
                and redis_url.port == 6379
                and redis_url.path == "/15"
            )
        except ValueError:
            valid = False
        if not valid:
            raise RuntimeError(
                "Redis integration tests require localhost:6379 database 15; "
                "set LIGHTHOUSE_TEST_REDIS_URL accordingly"
            )

    @staticmethod
    def _validate_elasticsearch_url():
        try:
            elasticsearch_url = urlsplit(TEST_ES_URL)
            valid = (
                elasticsearch_url.scheme in ("http", "https")
                and elasticsearch_url.hostname in ("localhost", "127.0.0.1")
                and (elasticsearch_url.port or 9200) == 9200
            )
        except ValueError:
            valid = False
        if not valid:
            raise RuntimeError(
                "Elasticsearch integration tests require localhost:9200; "
                "set LIGHTHOUSE_TEST_ELASTICSEARCH_URL accordingly"
            )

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
        self.db.execute(delete(self.models.EventRedrive))
        self.db.execute(delete(self.models.OutboxMessage))
        self.db.execute(delete(self.models.Alert))
        self.db.execute(delete(self.models.Event))
        self.db.execute(delete(self.models.APIKey))
        self.db.execute(delete(self.models.User))
        self.db.commit()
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

    def test_concurrent_api_abuse_persistence_creates_one_alert_and_outbox(self):
        api_key = self.models.APIKey(
            user_id=self.user.id,
            name="concurrent integration test",
            key_hash=uuid4().hex + uuid4().hex,
        )
        self.db.add(api_key)
        self.db.commit()
        credential_id = api_key.id
        barrier = threading.Barrier(8)

        def persist_alert():
            barrier.wait(timeout=10)
            return self.api_abuse._persist_api_abuse_alert(
                self.user.id,
                credential_id,
                101,
            )

        with patch.object(
            self.api_abuse,
            "SessionLocal",
            self.Session,
        ), ThreadPoolExecutor(max_workers=8) as executor:
            results = list(executor.map(lambda _: persist_alert(), range(8)))

        self.assertEqual(sum(results), 1)
        alerts = (
            self.db.query(self.models.Alert)
            .filter_by(
                user_id=self.user.id,
                alert_type=self.models.AlertType.API_ABUSE,
                source_identifier=f"api-key:{credential_id}",
                resolved=False,
            )
            .all()
        )
        self.assertEqual(len(alerts), 1)
        outbox = (
            self.db.query(self.models.OutboxMessage)
            .filter_by(alert_id=alerts[0].id, kind="PUBLISH_ALERT")
            .one()
        )
        self.assertIsNone(outbox.event_id)

        alerts[0].resolved = True
        self.db.commit()
        self.assertTrue(
            self.api_abuse._persist_api_abuse_alert(
                self.user.id,
                credential_id,
                101,
            )
        )
        self.assertEqual(
            self.db.query(self.models.Alert)
            .filter_by(
                user_id=self.user.id,
                alert_type=self.models.AlertType.API_ABUSE,
                source_identifier=f"api-key:{credential_id}",
                resolved=False,
            )
            .count(),
            1,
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

    def test_concurrent_reconciliation_runs_rearm_a_stranded_event_once(self):
        event = self._create_event()
        process_message = self.db.query(self.models.OutboxMessage).filter_by(
            event_id=event.id,
            kind="PROCESS_EVENT",
        ).one()
        process_message.status = "DISPATCHED"
        process_message.attempt_count = 1
        process_message.dispatched_at = datetime.now(timezone.utc) - timedelta(
            seconds=601
        )
        self.db.commit()
        barrier = threading.Barrier(2)

        def reconcile():
            barrier.wait(timeout=10)
            return self.tasks.reconcile_stranded_process_events()

        with patch.object(
            self.tasks,
            "SessionLocal",
            self.Session,
        ), ThreadPoolExecutor(max_workers=2) as executor:
            first = executor.submit(reconcile)
            second = executor.submit(reconcile)
            results = [first.result(timeout=10), second.result(timeout=10)]

        self.db.refresh(event)
        self.db.refresh(process_message)
        self.assertEqual(sum(result["recovered"] for result in results), 1)
        self.assertEqual(event.processing_status, "PENDING")
        self.assertEqual(process_message.status, "PENDING")
        self.assertEqual(process_message.attempt_count, 1)
        self.assertEqual(
            self.db.query(self.models.OutboxMessage)
            .filter_by(event_id=event.id, kind="PROCESS_EVENT")
            .count(),
            1,
        )

    def test_reconciliation_skips_an_event_locked_by_another_transaction(self):
        event = self._create_event()
        process_message = self.db.query(self.models.OutboxMessage).filter_by(
            event_id=event.id,
            kind="PROCESS_EVENT",
        ).one()
        process_message.status = "DISPATCHED"
        process_message.attempt_count = 1
        process_message.dispatched_at = datetime.now(timezone.utc) - timedelta(
            seconds=601
        )
        self.db.commit()

        locking_session = self.Session()
        try:
            (
                locking_session.query(self.models.Event)
                .filter_by(id=event.id)
                .with_for_update()
                .one()
            )
            with patch.object(
                self.tasks,
                "SessionLocal",
                self.Session,
            ):
                with ThreadPoolExecutor(max_workers=1) as executor:
                    result = executor.submit(
                        self.tasks.reconcile_stranded_process_events
                    ).result(timeout=10)
            self.assertEqual(result["recovered"], 0)
            locking_session.rollback()

            with patch.object(
                self.tasks,
                "SessionLocal",
                self.Session,
            ):
                recovered = self.tasks.reconcile_stranded_process_events()
        finally:
            locking_session.close()

        self.assertEqual(recovered["recovered"], 1)
        self.db.refresh(event)
        self.db.refresh(process_message)
        self.assertEqual(event.processing_status, "PENDING")
        self.assertEqual(process_message.status, "PENDING")

    def test_outbox_side_effects_dispatch_concurrently_after_durable_claim(self):
        event = self._create_event()
        barrier = threading.Barrier(2)
        dispatched_ids = []
        dispatched_lock = threading.Lock()

        def wait_until_both_claims_are_running(claim):
            barrier.wait(timeout=10)
            with dispatched_lock:
                dispatched_ids.append(claim["id"])
            return True

        with patch.object(
            self.tasks, "SessionLocal", self.Session
        ), patch.object(
            self.tasks,
            "_dispatch_outbox_claim",
            side_effect=wait_until_both_claims_are_running,
        ):
            self.assertEqual(self.tasks.dispatch_outbox(limit=2), 2)

        self.assertEqual(len(set(dispatched_ids)), 2)
        messages = (
            self.db.query(self.models.OutboxMessage)
            .filter_by(event_id=event.id)
            .all()
        )
        self.assertEqual({message.status for message in messages}, {"DISPATCHED"})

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

    def test_concurrent_events_crossing_same_threshold_create_one_alert(self):
        source = f"concurrent-alert-{uuid4().hex}"
        timestamp = datetime.now(timezone.utc)
        events = [
            self.models.Event(
                user_id=self.user.id,
                source=source,
                severity="HIGH",
                message="failed_login",
                timestamp=timestamp,
            )
            for _ in range(11)
        ]
        self.db.add_all(events)
        self.db.commit()
        event_ids = [event.id for event in events[-2:]]
        start = threading.Barrier(2)

        def evaluate(event_id):
            with self.Session() as db:
                event = db.query(self.models.Event).filter_by(id=event_id).one()
                start.wait(timeout=10)
                return len(self.tasks.run_all_rules(db, event))

        with ThreadPoolExecutor(max_workers=2) as executor:
            results = list(executor.map(evaluate, event_ids))

        self.assertEqual(sorted(results), [0, 1])
        self.assertEqual(
            self.db.query(self.models.Alert)
            .filter_by(
                user_id=self.user.id,
                alert_type=self.models.AlertType.BRUTE_FORCE,
                source_identifier=source,
                resolved=False,
            )
            .count(),
            1,
        )

    def test_postgres_event_and_initial_outbox_are_atomic(self):
        event = self._create_event()
        rows = self.db.query(self.models.OutboxMessage).filter_by(
            event_id=event.id
        ).all()
        self.assertEqual(
            {row.kind for row in rows},
            {"PROCESS_EVENT", "PUBLISH_EVENT"},
        )

        before = self.db.query(func.count(self.models.Event.id)).scalar()

        def fail_commit(_session):
            raise RuntimeError("force transaction rollback")

        sqlalchemy_event.listen(self.db, "before_commit", fail_commit)
        try:
            with self.assertRaisesRegex(RuntimeError, "force transaction rollback"):
                self._create_event()
        finally:
            sqlalchemy_event.remove(self.db, "before_commit", fail_commit)

        self.assertEqual(
            self.db.query(func.count(self.models.Event.id)).scalar(),
            before,
        )
        self.assertEqual(
            self.db.query(func.count(self.models.OutboxMessage.id))
            .filter(self.models.OutboxMessage.event_id != event.id)
            .scalar(),
            0,
        )

    def test_postgres_recovery_requeues_expired_event_and_dead_letters_exhausted_outbox(self):
        stale_event = self._create_event()
        stale_event.processing_status = "PROCESSING"
        stale_event.processing_attempts = 1
        stale_event.processing_token = "expired-test-claim"
        stale_event.processing_lease_until = datetime.now(timezone.utc) - timedelta(
            seconds=1
        )

        dead_letter = self.db.query(self.models.OutboxMessage).filter_by(
            event_id=stale_event.id,
            kind="PUBLISH_EVENT",
        ).one()
        dead_letter.status = "PROCESSING"
        dead_letter.attempt_count = self.tasks.OUTBOX_MAX_ATTEMPTS
        dead_letter.lease_until = datetime.now(timezone.utc) - timedelta(seconds=1)
        dead_letter.claim_token = "expired-outbox-claim"
        self.db.commit()

        with patch.object(self.tasks, "SessionLocal", self.Session):
            result = self.tasks.recover_pipeline_state()

        self.db.refresh(stale_event)
        self.db.refresh(dead_letter)
        self.assertEqual(result, {"outbox": 1, "events": 1})
        self.assertEqual(stale_event.processing_status, "FAILED")
        self.assertEqual(dead_letter.status, "DEAD_LETTER")

    def test_celery_broker_failure_leaves_process_message_retryable(self):
        from celery import Celery

        event = self._create_event()
        self._mark_outbox_dispatched(event.id, "PUBLISH_EVENT")
        unavailable_broker = Celery(
            "isolated-broker-failure",
            broker="redis://127.0.0.1:1/15",
        )
        unavailable_broker.conf.update(
            broker_connection_timeout=1,
            broker_transport_options={
                "socket_connect_timeout": 1,
                "socket_timeout": 1,
            },
        )
        try:
            with patch.object(self.tasks, "SessionLocal", self.Session):
                with patch.object(
                    self.tasks.process_event,
                    "apply_async",
                    side_effect=lambda args, retry=False: unavailable_broker.send_task(
                        "app.tasks.process_event",
                        args=args,
                        retry=retry,
                    ),
                ):
                    self.assertEqual(self.tasks.dispatch_outbox(), 0)
        finally:
            unavailable_broker.close()

        row = self.db.query(self.models.OutboxMessage).filter_by(
            event_id=event.id,
            kind="PROCESS_EVENT",
        ).one()
        self.assertEqual(row.status, "PENDING")
        self.assertEqual(row.attempt_count, 1)
        self.assertIsNotNone(row.last_error)

    def test_redis_failure_retries_after_recovery_and_channels_are_isolated(self):
        import redis.asyncio as redis_async

        event = self._create_event()
        self._mark_outbox_dispatched(event.id, "PROCESS_EVENT")
        real_get_redis = self.tasks.get_redis

        def unavailable_redis(socket_timeout=None):
            return redis_async.from_url(
                "redis://127.0.0.1:1/15",
                decode_responses=True,
                socket_timeout=0.2,
            )

        with patch.object(
            self.tasks, "SessionLocal", self.Session
        ), patch.object(self.tasks, "get_redis", side_effect=unavailable_redis):
            self.assertEqual(self.tasks.dispatch_outbox(), 0)

        event_message = self.db.query(self.models.OutboxMessage).filter_by(
            event_id=event.id,
            kind="PUBLISH_EVENT",
        ).one()
        self.assertEqual(event_message.status, "PENDING")
        self.assertEqual(event_message.attempt_count, 1)
        event_message.available_at = datetime.now(timezone.utc)
        self.db.commit()

        with patch.object(
            self.tasks, "SessionLocal", self.Session
        ), patch.object(self.tasks, "get_redis", side_effect=real_get_redis):
            self.assertEqual(self.tasks.dispatch_outbox(), 1)
        self.db.refresh(event_message)
        self.assertEqual(event_message.status, "DISPATCHED")

        async def verify_user_channels():
            import redis.asyncio as redis_async

            first = redis_async.from_url(TEST_REDIS_URL, decode_responses=True)
            second = redis_async.from_url(TEST_REDIS_URL, decode_responses=True)
            first_sub = first.pubsub()
            second_sub = second.pubsub()
            first_user_id = uuid4().int % 2_000_000_000 + 1
            second_user_id = first_user_id + 1
            first_channel = self.tasks.user_event_channel(first_user_id)
            second_channel = self.tasks.user_event_channel(second_user_id)
            try:
                await first_sub.subscribe(first_channel)
                await second_sub.subscribe(second_channel)
                await first_sub.get_message(timeout=1)
                await second_sub.get_message(timeout=1)
                payload = {
                    "id": 981234,
                    "source": "integration",
                    "severity": "LOW",
                    "message": "no sensitive data",
                    "timestamp": datetime.now(timezone.utc).isoformat(),
                    "user_id": first_user_id,
                }
                await self.tasks._publish_event_payload(payload)
                await self.tasks._publish_event_payload(payload)
                received = []
                for _ in range(2):
                    message = await asyncio.wait_for(
                        first_sub.get_message(
                            ignore_subscribe_messages=True,
                            timeout=2,
                        ),
                        timeout=3,
                    )
                    received.append(json.loads(message["data"]))
                isolated = await second_sub.get_message(
                    ignore_subscribe_messages=True,
                    timeout=0.1,
                )
                self.assertIsNone(isolated)
                self.assertEqual([item["id"] for item in received], [981234, 981234])
            finally:
                await first_sub.aclose()
                await second_sub.aclose()
                await first.aclose()
                await second.aclose()

        asyncio.run(verify_user_channels())

    def test_elasticsearch_failure_retries_and_duplicate_indexing_is_stable(self):
        from elasticsearch import Elasticsearch

        es_module = importlib.import_module("app.es_client")
        application_index = es_module.INDEX_NAME
        disposable_index = f"lighthouse-test-events-{uuid4().hex}"
        self.assertFalse(
            es_module.es_client.indices.exists(index=disposable_index),
            "Refusing to use an Elasticsearch index that already exists",
        )

        with patch.object(es_module, "INDEX_NAME", disposable_index):
            try:
                es_module.ensure_index()
                event = self._create_event()
                self._mark_outbox_dispatched(event.id, "PROCESS_EVENT")
                self._mark_outbox_dispatched(event.id, "PUBLISH_EVENT")
                self.db.add(
                    self.models.OutboxMessage(
                        event_id=event.id,
                        kind="INDEX_EVENT",
                        dedupe_key=f"test-event:{event.id}:index",
                    )
                )
                self.db.commit()

                application_document_exists = (
                    es_module.es_client.indices.exists(index=application_index)
                    and es_module.es_client.exists(
                        index=application_index,
                        id=str(event.id),
                    )
                )
                application_document = (
                    es_module.es_client.get(
                        index=application_index,
                        id=str(event.id),
                    )["_source"]
                    if application_document_exists
                    else None
                )

                unavailable = Elasticsearch(
                    "http://127.0.0.1:19201",
                    request_timeout=0.2,
                    max_retries=0,
                )
                try:
                    with patch.object(es_module, "es_client", unavailable), patch.object(
                        self.tasks, "SessionLocal", self.Session
                    ):
                        self.assertEqual(self.tasks.dispatch_outbox(), 0)
                finally:
                    unavailable.close()

                index_message = self.db.query(self.models.OutboxMessage).filter_by(
                    event_id=event.id,
                    kind="INDEX_EVENT",
                ).one()
                self.assertEqual(index_message.status, "PENDING")
                index_message.available_at = datetime.now(timezone.utc)
                self.db.commit()

                with patch.object(self.tasks, "SessionLocal", self.Session):
                    self.assertEqual(self.tasks.dispatch_outbox(), 1)

                payload = self.tasks._event_payload(event)
                es_module.index_event(event.id, payload)
                es_module.es_client.indices.refresh(index=disposable_index)
                count = es_module.es_client.count(
                    index=disposable_index,
                    query={"ids": {"values": [str(event.id)]}},
                )["count"]
                self.assertEqual(count, 1)

                self.assertEqual(
                    es_module.es_client.indices.exists(index=application_index)
                    and es_module.es_client.exists(
                        index=application_index,
                        id=str(event.id),
                    ),
                    application_document_exists,
                    "The integration test must not add or replace a document "
                    "in the application index",
                )
                if application_document_exists:
                    self.assertEqual(
                        es_module.es_client.get(
                            index=application_index,
                            id=str(event.id),
                        )["_source"],
                        application_document,
                    )
            finally:
                if es_module.es_client.indices.exists(index=disposable_index):
                    es_module.es_client.indices.delete(index=disposable_index)

    def test_real_celery_worker_processes_dispatched_event(self):
        import redis
        from celery.signals import before_task_publish

        database_url = make_url(os.environ["LIGHTHOUSE_TEST_POSTGRES_URL"])
        queue_name = f"lighthouse-test-{uuid4().hex}"
        worker_database_url = database_url.update_query_dict(
            {"options": f"-csearch_path={self.schema}"}
        ).render_as_string(hide_password=False)
        worker_environment = os.environ.copy()
        worker_environment.update(
            {
                "DATABASE_URL": worker_database_url,
                "REDIS_URL": TEST_REDIS_URL,
                "ELASTICSEARCH_URL": TEST_ES_URL,
            }
        )
        parsed_worker_database_url = make_url(worker_database_url)
        self.assertEqual(parsed_worker_database_url.database, "lighthouse_stage3_review")
        self.assertIn(parsed_worker_database_url.host, ("localhost", "127.0.0.1"))
        self.assertEqual(parsed_worker_database_url.port, 5433)
        self.assertEqual(parsed_worker_database_url.username, "lighthouse_user")
        self.assertEqual(
            parsed_worker_database_url.query["options"],
            f"-csearch_path={self.schema}",
        )
        self.assertEqual(worker_environment["REDIS_URL"], TEST_REDIS_URL)
        self.assertEqual(worker_environment["ELASTICSEARCH_URL"], TEST_ES_URL)

        redis_client = redis.Redis.from_url(TEST_REDIS_URL)
        queue_binding_key = f"_kombu.binding.{queue_name}"
        queue_keys = list(redis_client.scan_iter(match=f"{queue_name}*"))
        queue_namespace_is_new = not queue_keys and not redis_client.exists(
            queue_binding_key
        )
        task_result_keys = set()

        def capture_task_result_key(sender=None, headers=None, **_kwargs):
            if (
                sender != self.tasks.process_event.name
                or not isinstance(headers, dict)
            ):
                return
            task_id = headers.get("id")
            if not isinstance(task_id, str):
                return
            result_key = f"celery-task-meta-{task_id}"
            if not redis_client.exists(result_key):
                task_result_keys.add(result_key)

        try:
            self.assertTrue(
                queue_namespace_is_new,
                "Refusing to use a pre-existing Redis queue namespace",
            )
            before_task_publish.connect(
                capture_task_result_key,
                weak=False,
                dispatch_uid="lighthouse.test.capture_task_result_key",
            )
            with tempfile.TemporaryDirectory(
                prefix="lighthouse-worker-metrics-"
            ) as multiprocess_dir:
                worker_environment["PROMETHEUS_MULTIPROC_DIR"] = multiprocess_dir
                with socket.socket() as metrics_socket:
                    metrics_socket.bind(("127.0.0.1", 0))
                    metrics_port = metrics_socket.getsockname()[1]
                worker_environment["PROMETHEUS_WORKER_PORT"] = str(metrics_port)

                previous_queue = self.tasks.celery_app.conf.task_default_queue
                self.tasks.celery_app.conf.task_default_queue = queue_name
                try:
                    self._run_worker_processing_check(
                        worker_environment,
                        queue_name,
                        metrics_port,
                    )
                finally:
                    self.tasks.celery_app.conf.task_default_queue = previous_queue
        finally:
            before_task_publish.disconnect(
                capture_task_result_key,
                dispatch_uid="lighthouse.test.capture_task_result_key",
            )
            for result_key in task_result_keys:
                redis_client.delete(result_key)
            if queue_namespace_is_new:
                queue_keys = list(redis_client.scan_iter(match=f"{queue_name}*"))
                if redis_client.exists(queue_binding_key):
                    queue_keys.append(queue_binding_key)
                if queue_keys:
                    redis_client.delete(*queue_keys)
            redis_client.close()

    def _run_worker_processing_check(
        self,
        worker_environment,
        queue_name,
        metrics_port,
    ):
        worker = subprocess.Popen(
            [
                sys.executable,
                "-m",
                "celery",
                "-A",
                "app.celery_app",
                "worker",
                "--queues",
                queue_name,
                "--pool=solo",
                "--loglevel=WARNING",
                "--without-gossip",
                "--without-mingle",
                "--without-heartbeat",
            ],
            cwd=os.path.dirname(os.path.dirname(__file__)),
            env=worker_environment,
            stdout=subprocess.PIPE,
            stderr=subprocess.STDOUT,
            text=True,
        )
        try:
            deadline = time.monotonic() + 20
            ready = False
            while time.monotonic() < deadline:
                if worker.poll() is not None:
                    output = worker.communicate()[0]
                    self.fail(f"Celery worker exited during startup:\n{output[-4000:]}")
                try:
                    with urlopen(
                        f"http://127.0.0.1:{metrics_port}/metrics",
                        timeout=0.5,
                    ):
                        ready = True
                        break
                except OSError:
                    pass
                time.sleep(0.25)
            self.assertTrue(ready, "Disposable Celery worker did not become ready")

            event = self._create_event_not_in_application_schema()
            self._mark_outbox_dispatched(event.id, "PUBLISH_EVENT")
            with patch.object(self.tasks, "SessionLocal", self.Session):
                self.assertEqual(self.tasks.dispatch_outbox(), 1)

            deadline = time.monotonic() + 20
            while time.monotonic() < deadline:
                self.db.expire(event)
                if event.processing_status == "PROCESSED":
                    break
                time.sleep(0.2)
            self.assertEqual(event.processing_status, "PROCESSED")
            with urlopen(
                f"http://127.0.0.1:{metrics_port}/metrics",
                timeout=3,
            ) as response:
                metrics = response.read().decode()
            self.assertIn("lighthouse_events_processed_total", metrics)
            self.assertNotRegex(metrics, r"user_id=|event_id=")
        finally:
            if worker.poll() is None:
                worker.terminate()
            try:
                worker.communicate(timeout=10)
            except subprocess.TimeoutExpired:
                worker.kill()
                worker.communicate(timeout=5)



    def test_terminated_processing_process_is_recovered(self):
        event = self._create_event()
        event_id = event.id
        user_id = event.user_id
        self._mark_outbox_dispatched(event.id, "PROCESS_EVENT")
        self._mark_outbox_dispatched(event.id, "PUBLISH_EVENT")
        self.db.close()

        context = multiprocessing.get_context("fork")
        entered_rules = context.Event()

        def blocked_processor():
            self.engine.dispose(close=False)
            self.tasks.SessionLocal = self.Session

            def block(db, event, commit):
                if commit:
                    raise AssertionError("event rules must share the transaction")
                entered_rules.set()
                time.sleep(30)
                return []

            self.tasks.run_all_rules = block
            self.tasks.process_event(event_id)

        process = context.Process(target=blocked_processor)
        try:
            process.start()
            self.assertTrue(
                entered_rules.wait(timeout=15),
                "processor did not enter the event-processing transaction",
            )
        finally:
            if process.pid is not None:
                if process.is_alive():
                    process.terminate()
                process.join(timeout=10)
                if process.is_alive():
                    process.kill()
                    process.join(timeout=5)
                process.close()

        self.db = self.Session()
        event = self.db.query(self.models.Event).filter_by(id=event_id).one()
        self.assertEqual(event.processing_status, "PROCESSING")
        event.processing_lease_until = datetime.now(timezone.utc) - timedelta(
            seconds=1
        )
        self.db.commit()

        with patch.object(self.tasks, "SessionLocal", self.Session):
            self.assertEqual(
                self.tasks._recover_stale_events(datetime.now(timezone.utc)),
                1,
            )

        self.db.refresh(event)
        self.assertEqual(event.processing_status, "FAILED")
        retry_message = self.db.query(self.models.OutboxMessage).filter_by(
            event_id=event.id,
            kind="PROCESS_EVENT",
            dedupe_key=f"event:{event.id}:process:1",
        ).one()
        self.assertEqual(retry_message.status, "PENDING")
        retry_time = datetime.now(timezone.utc) - timedelta(seconds=1)
        event.next_retry_at = retry_time
        retry_message.available_at = retry_time
        self.db.commit()

        def create_single_alert(db, event, commit):
            self.assertFalse(commit)
            alert = self.models.Alert(
                user_id=event.user_id,
                alert_type=self.models.AlertType.API_ABUSE,
                severity=self.models.AlertSeverity.HIGH,
                source_identifier=event.source,
                description="recovered integration test alert",
            )
            db.add(alert)
            db.flush()
            return [alert]

        with patch.object(
            self.tasks, "SessionLocal", self.Session
        ), patch.object(self.tasks, "run_all_rules", side_effect=create_single_alert):
            self.assertTrue(self.tasks.process_event(event_id))
            self.assertFalse(self.tasks.process_event(event_id))

        self.db.refresh(event)
        self.assertEqual(event.processing_status, "PROCESSED")
        self.assertEqual(event.processing_attempts, 2)
        self.assertEqual(
            self.db.query(self.models.Alert)
            .filter_by(user_id=user_id)
            .count(),
            1,
        )
        self.assertEqual(
            self.db.query(self.models.OutboxMessage)
            .filter_by(
                event_id=event.id,
                kind="INDEX_EVENT",
                dedupe_key=f"event:{event.id}:index",
            )
            .count(),
            1,
        )

    def _create_event_not_in_application_schema(self):
        while True:
            event = self._create_event()
            with self.admin_engine.connect() as connection:
                application_table_exists = connection.execute(
                    text("SELECT to_regclass('public.events') IS NOT NULL")
                ).scalar_one()
                if not application_table_exists:
                    return event
                collision = connection.execute(
                    text("SELECT EXISTS (SELECT 1 FROM public.events WHERE id = :id)"),
                    {"id": event.id},
                ).scalar_one()
            if not collision:
                return event

if __name__ == "__main__":
    unittest.main()
