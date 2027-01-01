import importlib
import importlib.util
import asyncio
import hashlib
import os
import sys
import tempfile
import threading
import unittest
from datetime import datetime
from datetime import timezone
from pathlib import Path
from unittest.mock import MagicMock
from unittest.mock import patch

from fastapi import FastAPI
from fastapi.testclient import TestClient
from sqlalchemy import create_engine
from sqlalchemy import CheckConstraint
from sqlalchemy import Column
from sqlalchemy import DateTime
from sqlalchemy import ForeignKey
from sqlalchemy import Index
from sqlalchemy import Integer
from sqlalchemy import MetaData
from sqlalchemy import String
from sqlalchemy import Table
from sqlalchemy.orm import sessionmaker
from alembic.migration import MigrationContext
from alembic.operations import Operations
from urllib.parse import urlsplit

import redis.asyncio as redis
from slowapi.middleware import SlowAPIMiddleware


TEST_SECRET = "K9x!mP2vQ7rT4wZ8bN1cF6hJ3kL5nR0s"
TEST_DATABASE_URL = "postgresql://testuser:testpass@db:5432/testdb"
TEST_REDIS_URL = "redis://redis:6379/0"
TEST_ES_URL = "http://elasticsearch:9200"


class FakeRedis:
    def __init__(self):
        self.clock = 1000.0
        self.requests = {}
        self.episodes = {}
        self.lock = threading.Lock()
        self.unavailable = False

    async def eval(self, script, number_of_keys, *args):
        if self.unavailable:
            raise ConnectionError("controlled Redis outage")
        if number_of_keys == 1:
            episode_key, request_id = args
            with self.lock:
                if self.episodes.get(episode_key) == request_id:
                    del self.episodes[episode_key]
            return 1

        requests_key, episode_key, request_id, threshold, window = args
        threshold = int(threshold)
        window = int(window)
        with self.lock:
            recent = [
                (timestamp, identity)
                for timestamp, identity in self.requests.get(requests_key, [])
                if timestamp > self.clock - window
            ]
            recent.append((self.clock, request_id))
            self.requests[requests_key] = recent
            if len(recent) <= threshold:
                self.episodes.pop(episode_key, None)
                return [len(recent), 0]
            if episode_key not in self.episodes:
                self.episodes[episode_key] = request_id
                return [len(recent), 1]
            return [len(recent), 0]

    async def aclose(self):
        return None


def _load_modules():
    env = {
        "JWT_SECRET_KEY": TEST_SECRET,
        "JWT_ALGORITHM": "HS256",
        "ACCESS_TOKEN_EXPIRE_MINUTES": "15",
        "DATABASE_URL": TEST_DATABASE_URL,
        "REDIS_URL": TEST_REDIS_URL,
        "ELASTICSEARCH_URL": TEST_ES_URL,
    }
    for name in (
        "app.api_abuse",
        "app.crud.api_keys",
        "app.crud.alerts",
        "app.crud.events",
        "app.crud.user",
        "app.detection.rules",
        "app.dependencies",
        "app.auth_utils",
        "app.schemas.schemas",
        "app.routers.auth",
        "app.routers.events",
        "app.database",
        "app.models.models",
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
        auth_utils = importlib.import_module("app.auth_utils")
        api_keys = importlib.import_module("app.crud.api_keys")
        dependencies = importlib.import_module("app.dependencies")
        abuse = importlib.import_module("app.api_abuse")
        auth = importlib.import_module("app.routers.auth")
        events = importlib.import_module("app.routers.events")
        rules = importlib.import_module("app.detection.rules")
    return (
        database,
        models,
        auth_utils,
        api_keys,
        dependencies,
        abuse,
        auth,
        events,
        rules,
    )


class TestAPIAbuseDetection(unittest.TestCase):
    def setUp(self):
        (
            self.database,
            self.models,
            self.auth_utils,
            self.api_keys,
            self.dependencies,
            self.abuse,
            self.auth,
            self.events,
            self.rules,
        ) = _load_modules()
        self.temp_dir = tempfile.TemporaryDirectory()
        self.engine = create_engine(
            f"sqlite:///{self.temp_dir.name}/api-abuse.sqlite",
            connect_args={"timeout": 30, "check_same_thread": False},
        )
        self.database.Base.metadata.create_all(self.engine)
        self.Session = sessionmaker(
            bind=self.engine,
            autocommit=False,
            autoflush=False,
        )
        self.abuse.SessionLocal = self.Session
        self.redis = FakeRedis()
        self.abuse.get_redis = lambda **_kwargs: self.redis

        db = self.Session()
        self.alice_id, self.alice_username = self._create_user(db, "alice")
        self.bob_id, _ = self._create_user(db, "bob")
        self.alice_key_id, self.alice_secret = self._create_key(
            db, self.alice_id, "alice primary"
        )
        self.alice_key_2_id, self.alice_secret_2 = self._create_key(
            db, self.alice_id, "alice second"
        )
        self.bob_key_id, self.bob_secret = self._create_key(
            db, self.bob_id, "bob primary"
        )
        db.close()

        self.app = FastAPI()
        self.app.include_router(self.auth.router)
        self.app.include_router(self.events.router)
        self.app.state.limiter = self.events.limiter
        self.app.add_middleware(SlowAPIMiddleware)

        def override_db():
            session = self.Session()
            try:
                yield session
            finally:
                session.close()

        self.app.dependency_overrides[self.dependencies.get_db] = override_db
        self.client = TestClient(self.app)

    def tearDown(self):
        self.client.close()
        self.engine.dispose()
        self.temp_dir.cleanup()

    def _create_user(self, db, username):
        user = self.models.User(
            username=username,
            email=f"{username}@example.test",
            hashed_password="test-hash",
        )
        db.add(user)
        db.commit()
        db.refresh(user)
        return user.id, user.username

    def _create_key(self, db, user_id, name):
        raw_key = self.api_keys.generate_api_key()
        record = self.api_keys.create_api_key(
            db,
            user_id,
            name,
            self.api_keys.hash_api_key(raw_key),
        )
        return record.id, raw_key

    @property
    def api_key_headers(self):
        return {"Authorization": f"Bearer {self.alice_secret}"}

    def _send_requests(self, count, secret=None):
        headers = {"Authorization": f"Bearer {secret or self.alice_secret}"}
        return [
            self.client.get("/events", headers=headers)
            for _ in range(count)
        ]

    def _api_abuse_alerts(self, user_id=None):
        db = self.Session()
        try:
            query = db.query(self.models.Alert).filter(
                self.models.Alert.alert_type == self.models.AlertType.API_ABUSE,
            )
            if user_id is not None:
                query = query.filter(self.models.Alert.user_id == user_id)
            return query.order_by(self.models.Alert.id).all()
        finally:
            db.close()

    def test_api_abuse_alert_is_queued_without_a_synthetic_event(self):
        self._send_requests(101)
        db = self.Session()
        try:
            alert = db.query(self.models.Alert).one()
            message = (
                db.query(self.models.OutboxMessage)
                .filter_by(alert_id=alert.id)
                .one()
            )
            self.assertIsNone(message.event_id)
            self.assertEqual(message.kind, "PUBLISH_ALERT")
            self.assertEqual(db.query(self.models.Event).count(), 0)
        finally:
            db.close()

    def test_99_and_100_requests_do_not_alert_but_101st_does(self):
        self._send_requests(99)
        self.assertEqual(self._api_abuse_alerts(), [])
        self._send_requests(1)
        self.assertEqual(self._api_abuse_alerts(), [])
        self._send_requests(1)

        alerts = self._api_abuse_alerts()
        self.assertEqual(len(alerts), 1)
        self.assertEqual(alerts[0].user_id, self.alice_id)
        self.assertEqual(alerts[0].severity, self.models.AlertSeverity.HIGH)
        self.assertEqual(
            alerts[0].source_identifier,
            f"api-key:{self.alice_key_id}",
        )
        self.assertIn("101 requests", alerts[0].description)
        self.assertIn("10 seconds", alerts[0].description)

    def test_sliding_window_discards_requests_older_than_ten_seconds(self):
        self._send_requests(100)
        self.redis.clock += 10.001
        self._send_requests(100)
        self.assertEqual(self._api_abuse_alerts(), [])

    def test_different_api_credentials_are_counted_independently(self):
        self._send_requests(60, self.alice_secret)
        self._send_requests(60, self.alice_secret_2)
        self.assertEqual(self._api_abuse_alerts(), [])
        self._send_requests(41, self.alice_secret)
        alerts = self._api_abuse_alerts()
        self.assertEqual(len(alerts), 1)
        self.assertEqual(
            alerts[0].source_identifier,
            f"api-key:{self.alice_key_id}",
        )

    def test_different_users_are_not_combined_or_misattributed(self):
        self._send_requests(60, self.alice_secret)
        self._send_requests(60, self.bob_secret)
        self.assertEqual(self._api_abuse_alerts(), [])
        self._send_requests(41, self.bob_secret)

        alerts = self._api_abuse_alerts()
        self.assertEqual(len(alerts), 1)
        self.assertEqual(alerts[0].user_id, self.bob_id)
        self.assertEqual(
            alerts[0].source_identifier,
            f"api-key:{self.bob_key_id}",
        )

    def test_invalid_and_revoked_keys_are_not_counted(self):
        before = self.abuse.API_ABUSE_REQUESTS._value.get()
        invalid = self.client.get(
            "/events",
            headers={"Authorization": "Bearer lhk_invalid"},
        )
        self.assertEqual(invalid.status_code, 401)

        db = self.Session()
        try:
            self.assertTrue(
                self.api_keys.revoke_api_key(
                    db,
                    self.alice_key_id,
                    self.alice_id,
                )
            )
        finally:
            db.close()

        revoked = self.client.get("/events", headers=self.api_key_headers)
        self.assertEqual(revoked.status_code, 401)
        self.assertEqual(self.abuse.API_ABUSE_REQUESTS._value.get(), before)

    def test_jwt_authentication_continues_and_is_not_counted_as_api_key_traffic(self):
        token = self.auth_utils.create_access_token({"sub": self.alice_username})
        before = self.abuse.API_ABUSE_REQUESTS._value.get()
        response = self.client.get(
            "/events",
            headers={"Authorization": f"Bearer {token}"},
        )

        self.assertEqual(response.status_code, 200)
        self.assertEqual(self.abuse.API_ABUSE_REQUESTS._value.get(), before)
        self.assertEqual(self._api_abuse_alerts(), [])

    def test_arbitrary_security_events_do_not_count_as_api_requests(self):
        db = self.Session()
        try:
            events = [
                self.models.Event(
                    user_id=self.alice_id,
                    source="same-event-source",
                    severity="HIGH",
                    message="req",
                )
                for _ in range(150)
            ]
            db.add_all(events)
            db.commit()
            self.rules.run_all_rules(db, events[-1])
        finally:
            db.close()

        self.assertEqual(self._api_abuse_alerts(), [])

    def test_api_key_event_ingestion_remains_in_the_existing_pipeline(self):
        response = self.client.post(
            "/events/ingest",
            headers=self.api_key_headers,
            json={
                "source": "unit-test",
                "severity": "LOW",
                "message": "ordinary-event",
            },
        )

        self.assertEqual(response.status_code, 202)
        self.assertEqual(response.json()["user_id"], self.alice_id)
        db = self.Session()
        try:
            event = db.query(self.models.Event).one()
            kinds = {
                row.kind
                for row in db.query(self.models.OutboxMessage)
                .filter_by(event_id=event.id)
                .all()
            }
            self.assertEqual(kinds, {"PROCESS_EVENT", "PUBLISH_EVENT"})
        finally:
            db.close()

    def test_concurrent_requests_cross_threshold_once_and_create_one_alert(self):
        from concurrent.futures import ThreadPoolExecutor

        violations_before = self.abuse.API_ABUSE_THRESHOLD_VIOLATIONS._value.get()
        self._send_requests(90)
        with ThreadPoolExecutor(max_workers=20) as executor:
            responses = list(
                executor.map(
                    lambda _: self.client.get(
                        "/events",
                        headers=self.api_key_headers,
                    ),
                    range(30),
                )
            )

        self.assertTrue(all(response.status_code == 200 for response in responses))
        alerts = self._api_abuse_alerts()
        self.assertEqual(len(alerts), 1)
        self.assertEqual(
            self.abuse.API_ABUSE_THRESHOLD_VIOLATIONS._value.get()
            - violations_before,
            1,
        )

    def test_sliding_window_lua_script_against_isolated_test_redis(self):
        test_redis_url = os.getenv("LIGHTHOUSE_TEST_REDIS_URL")
        if not test_redis_url:
            self.skipTest("LIGHTHOUSE_TEST_REDIS_URL is not configured")
        try:
            parsed_url = urlsplit(test_redis_url)
            valid = (
                parsed_url.scheme == "redis"
                and parsed_url.hostname in ("localhost", "127.0.0.1")
                and parsed_url.port == 6379
                and parsed_url.path == "/15"
            )
        except ValueError:
            valid = False
        if not valid:
            self.fail(
                "API-abuse Redis integration test requires localhost Redis "
                "database 15"
            )

        credential_id = self.alice_key_2_id
        scope = hashlib.sha256(credential_id.encode("utf-8")).hexdigest()
        keys = (
            f"lighthouse:api-abuse:{{{scope}}}:requests",
            f"lighthouse:api-abuse:{{{scope}}}:episode",
        )
        cleanup_client = redis.from_url(
            test_redis_url,
            decode_responses=True,
        )
        self.abuse.get_redis = lambda **kwargs: redis.from_url(
            test_redis_url,
            decode_responses=True,
            socket_timeout=kwargs.get("socket_timeout"),
        )

        async def run_test():
            try:
                await cleanup_client.ping()
                for _ in range(101):
                    await self.abuse.observe_api_key_request(
                        self.alice_id,
                        credential_id,
                    )
                self.assertEqual(
                    await cleanup_client.zcard(keys[0]),
                    101,
                )
                self.assertIsNotNone(await cleanup_client.get(keys[1]))
            finally:
                await cleanup_client.delete(*keys)
                await cleanup_client.aclose()

        asyncio.run(run_test())
        alerts = self._api_abuse_alerts(self.alice_id)
        self.assertEqual(len(alerts), 1)

    def test_resolved_alert_can_be_created_again_for_a_new_episode(self):
        self._send_requests(101)
        db = self.Session()
        try:
            alert = db.query(self.models.Alert).one()
            alert.resolved = True
            db.commit()
        finally:
            db.close()

        self.redis.clock += 10.001
        self._send_requests(101)
        self.assertEqual(len(self._api_abuse_alerts()), 2)

    def test_api_key_is_only_returned_once_and_hash_is_never_serialized(self):
        token = self.auth_utils.create_access_token({"sub": self.alice_username})
        response = self.client.post(
            "/auth/api-keys",
            headers={"Authorization": f"Bearer {token}"},
            json={"name": "automation"},
        )
        self.assertEqual(response.status_code, 201)
        body = response.json()
        self.assertTrue(body["api_key"].startswith("lhk_"))
        self.assertNotIn("key_hash", body)

        listing = self.client.get(
            "/auth/api-keys",
            headers={"Authorization": f"Bearer {token}"},
        )
        self.assertEqual(listing.status_code, 200)
        self.assertNotIn(body["api_key"], listing.text)
        self.assertNotIn("key_hash", listing.text)

        db = self.Session()
        try:
            record = db.query(self.models.APIKey).filter_by(id=body["id"]).one()
            self.assertNotEqual(record.key_hash, body["api_key"])
            self.assertEqual(
                record.key_hash,
                self.api_keys.hash_api_key(body["api_key"]),
            )
        finally:
            db.close()

    def test_api_key_management_is_jwt_only_and_owner_scoped(self):
        token = self.auth_utils.create_access_token({"sub": self.alice_username})
        foreign_revoke = self.client.delete(
            f"/auth/api-keys/{self.bob_key_id}",
            headers={"Authorization": f"Bearer {token}"},
        )
        self.assertEqual(foreign_revoke.status_code, 404)

        forbidden = self.client.post(
            "/auth/api-keys",
            headers=self.api_key_headers,
            json={"name": "should-not-work"},
        )
        self.assertEqual(forbidden.status_code, 403)

    def test_api_key_and_eventless_outbox_migration_upgrades_and_downgrades(self):
        migration_path = (
            Path(__file__).resolve().parent.parent
            / "alembic"
            / "versions"
            / "72c3a6e19b4f_add_api_keys_and_eventless_alert_outbox.py"
        )
        spec = importlib.util.spec_from_file_location(
            "migration_api_keys", migration_path
        )
        migration = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(migration)

        engine = create_engine("sqlite:///:memory:")
        metadata = MetaData()
        users = Table(
            "users",
            metadata,
            Column("id", Integer, primary_key=True),
        )
        events = Table(
            "events",
            metadata,
            Column("id", Integer, primary_key=True),
        )
        alerts = Table(
            "alerts",
            metadata,
            Column("id", Integer, primary_key=True),
        )
        outbox = Table(
            "outbox_messages",
            metadata,
            Column("id", Integer, primary_key=True),
            Column(
                "event_id",
                Integer,
                ForeignKey("events.id", ondelete="CASCADE"),
                nullable=False,
            ),
            Column("alert_id", Integer, ForeignKey("alerts.id"), nullable=True),
            Column("kind", String(32), nullable=False),
            Column("dedupe_key", String(255), nullable=False, unique=True),
            Column("status", String(20), nullable=False, server_default="PENDING"),
            Column("attempt_count", Integer, nullable=False, server_default="0"),
            CheckConstraint(
                "kind IN "
                "('PROCESS_EVENT', 'INDEX_EVENT', 'PUBLISH_EVENT', 'PUBLISH_ALERT')",
                name="ck_outbox_messages_kind",
            ),
            CheckConstraint(
                "status IN ('PENDING', 'PROCESSING', 'DISPATCHED', 'DEAD_LETTER')",
                name="ck_outbox_messages_status",
            ),
            CheckConstraint(
                "attempt_count >= 0",
                name="ck_outbox_messages_attempt_count",
            ),
        )
        event_redrives = Table(
            "event_redrives",
            metadata,
            Column("id", Integer, primary_key=True),
            Column(
                "event_id",
                Integer,
                ForeignKey("events.id", ondelete="CASCADE"),
                nullable=False,
            ),
            Column(
                "outbox_message_id",
                Integer,
                ForeignKey("outbox_messages.id", ondelete="SET NULL"),
            ),
            Column(
                "actor_user_id",
                Integer,
                ForeignKey("users.id", ondelete="SET NULL"),
            ),
            Column("actor_username", String(50), nullable=False),
            Column("prior_processing_attempts", Integer, nullable=False),
            Column("prior_outbox_attempts", Integer, nullable=False),
            Column("created_at", DateTime(timezone=True), nullable=False),
            CheckConstraint(
                "prior_processing_attempts >= 0",
                name="ck_event_redrives_processing_attempts",
            ),
            CheckConstraint(
                "prior_outbox_attempts >= 0",
                name="ck_event_redrives_outbox_attempts",
            ),
        )
        Index("ix_event_redrives_event_id", event_redrives.c.event_id)
        metadata.create_all(engine)
        try:
            with engine.begin() as connection:
                connection.execute(users.insert().values(id=1))
                connection.execute(events.insert().values(id=1))
                connection.execute(alerts.insert().values(id=1))
                connection.execute(
                    outbox.insert().values(
                        id=1,
                        event_id=1,
                        kind="PUBLISH_EVENT",
                        dedupe_key="existing-event",
                    )
                )
                connection.execute(
                    event_redrives.insert().values(
                        id=1,
                        event_id=1,
                        actor_username="migration-test",
                        prior_processing_attempts=0,
                        prior_outbox_attempts=0,
                        created_at=datetime(2027, 1, 1, tzinfo=timezone.utc),
                    )
                )
                with patch.object(
                    migration,
                    "op",
                    Operations(MigrationContext.configure(connection)),
                ):
                    migration.upgrade()

                inspector = __import__("sqlalchemy").inspect(connection)
                self.assertIn("api_keys", inspector.get_table_names())
                event_id_column = next(
                    column
                    for column in inspector.get_columns("outbox_messages")
                    if column["name"] == "event_id"
                )
                self.assertTrue(event_id_column["nullable"])
                connection.execute(
                    outbox.insert().values(
                        id=2,
                        event_id=None,
                        alert_id=1,
                        kind="PUBLISH_ALERT",
                        dedupe_key="api-abuse-alert",
                    )
                )
                connection.exec_driver_sql(
                    "INSERT INTO event_redrives "
                    "(id, event_id, outbox_message_id, actor_username, "
                    "prior_processing_attempts, prior_outbox_attempts, created_at) "
                    "VALUES (2, NULL, 2, 'migration-test', 0, 1, "
                    "'2027-01-01T00:00:00')"
                )
                with patch.object(
                    migration,
                    "op",
                    Operations(MigrationContext.configure(connection)),
                ):
                    migration.downgrade()

                inspector = __import__("sqlalchemy").inspect(connection)
                self.assertNotIn("api_keys", inspector.get_table_names())
                self.assertFalse(
                    next(
                        column
                        for column in inspector.get_columns("outbox_messages")
                        if column["name"] == "event_id"
                    )["nullable"]
                )
                rows = connection.execute(
                    outbox.select().order_by(outbox.c.id)
                ).all()
                self.assertEqual([row.id for row in rows], [1])
                redrives = connection.execute(
                    event_redrives.select().order_by(event_redrives.c.id)
                ).all()
                self.assertEqual([row.id for row in redrives], [1])
        finally:
            engine.dispose()

    def test_redis_outage_fails_open_without_exposing_credentials(self):
        self.redis.unavailable = True
        with self.assertLogs("app.api_abuse", level="WARNING") as logs:
            response = self.client.get("/events", headers=self.api_key_headers)

        self.assertEqual(response.status_code, 200)
        self.assertTrue(
            all(self.alice_secret not in line for line in logs.output)
        )
        self.assertEqual(self._api_abuse_alerts(), [])


if __name__ == "__main__":
    unittest.main()
