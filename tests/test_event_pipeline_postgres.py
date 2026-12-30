import asyncio
import importlib
import json
import multiprocessing
import os
import subprocess
import sys
import tempfile
import threading
import time
import unittest
from urllib.request import urlopen
from concurrent.futures import ThreadPoolExecutor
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
        self.db.execute(delete(self.models.EventRedrive))
        self.db.execute(delete(self.models.OutboxMessage))
        self.db.execute(delete(self.models.Alert))
        self.db.execute(delete(self.models.Event))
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
            broker="redis://127.0.0.1:1/0",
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

    @unittest.skipUnless(
        os.getenv("LIGHTHOUSE_TEST_REDIS_URL"),
        "Set LIGHTHOUSE_TEST_REDIS_URL to enable disposable Redis integration tests",
    )
    def test_redis_failure_retries_after_recovery_and_channels_are_isolated(self):
        import redis.asyncio as redis_async

        event = self._create_event()
        self._mark_outbox_dispatched(event.id, "PROCESS_EVENT")
        real_get_redis = self.tasks.get_redis

        def unavailable_redis(socket_timeout=None):
            return redis_async.from_url(
                "redis://127.0.0.1:1/0",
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
            first_channel = self.tasks.user_event_channel(64001)
            second_channel = self.tasks.user_event_channel(64002)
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
                    "user_id": 64001,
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

    @unittest.skipUnless(
        os.getenv("LIGHTHOUSE_TEST_ELASTICSEARCH_URL"),
        "Set LIGHTHOUSE_TEST_ELASTICSEARCH_URL to enable disposable Elasticsearch tests",
    )
    def test_elasticsearch_failure_retries_and_duplicate_indexing_is_stable(self):
        from elasticsearch import Elasticsearch

        es_module = importlib.import_module("app.es_client")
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
        es_module.es_client.indices.refresh(index=es_module.INDEX_NAME)
        count = es_module.es_client.count(
            index=es_module.INDEX_NAME,
            query={"ids": {"values": [str(event.id)]}},
        )["count"]
        self.assertEqual(count, 1)

    @unittest.skipUnless(
        os.getenv("LIGHTHOUSE_TEST_REDIS_URL"),
        "Set LIGHTHOUSE_TEST_REDIS_URL to enable a real Celery worker test",
    )
    def test_real_celery_worker_processes_dispatched_event(self):
        database_url = make_url(os.environ["LIGHTHOUSE_TEST_POSTGRES_URL"])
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
        with tempfile.TemporaryDirectory(
            prefix="lighthouse-worker-metrics-"
        ) as multiprocess_dir:
            worker_environment["PROMETHEUS_MULTIPROC_DIR"] = multiprocess_dir
            worker_environment["PROMETHEUS_WORKER_PORT"] = "18001"
            self._run_worker_processing_check(worker_environment)

    def _run_worker_processing_check(self, worker_environment):
        worker = subprocess.Popen(
            [
                sys.executable,
                "-m",
                "celery",
                "-A",
                "app.celery_app",
                "worker",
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
                if self.tasks.process_event.app.control.ping(timeout=0.5):
                    ready = True
                    break
                time.sleep(0.25)
            self.assertTrue(ready, "Disposable Celery worker did not become ready")

            event = self._create_event()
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
            with urlopen("http://127.0.0.1:18001/metrics", timeout=3) as response:
                metrics = response.read().decode()
            self.assertIn("lighthouse_events_processed_total", metrics)
            self.assertNotRegex(metrics, r"user_id=|event_id=")
        finally:
            worker.terminate()
            try:
                worker.communicate(timeout=10)
            except subprocess.TimeoutExpired:
                worker.kill()
                worker.communicate(timeout=5)

    @unittest.skipUnless(
        os.getenv("LIGHTHOUSE_TEST_REDIS_URL"),
        "Set LIGHTHOUSE_TEST_REDIS_URL to enable process-termination recovery test",
    )
    def test_terminated_processing_process_is_recovered(self):
        event = self._create_event()
        event_id = event.id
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
        process.start()
        try:
            self.assertTrue(
                entered_rules.wait(timeout=15),
                "processor did not enter the event-processing transaction",
            )
        finally:
            process.terminate()
            process.join(timeout=10)
            if process.is_alive():
                process.kill()
                process.join(timeout=5)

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
        self.assertEqual(
            self.db.query(self.models.OutboxMessage)
            .filter_by(
                event_id=event.id,
                kind="PROCESS_EVENT",
                dedupe_key=f"event:{event.id}:process:1",
            )
            .count(),
            1,
        )

if __name__ == "__main__":
    unittest.main()
