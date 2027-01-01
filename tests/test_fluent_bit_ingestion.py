import importlib
import os
import sys
import unittest
from datetime import datetime, timezone
from unittest.mock import MagicMock
from unittest.mock import patch

from fastapi import FastAPI
from fastapi.testclient import TestClient
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker
from sqlalchemy.pool import StaticPool


TEST_SECRET = "K9x!mP2vQ7rT4wZ8bN1cF6hJ3kL5nR0s"
COLLECTOR_TOKEN = "test-fluent-bit-collector-token-0123456789"
TEST_DATABASE_URL = "postgresql://testuser:testpass@db:5432/testdb"
TEST_REDIS_URL = "redis://redis:6379/0"
TEST_ES_URL = "http://elasticsearch:9200"


def _load_modules():
    env = {
        "JWT_SECRET_KEY": TEST_SECRET,
        "JWT_ALGORITHM": "HS256",
        "ACCESS_TOKEN_EXPIRE_MINUTES": "15",
        "DATABASE_URL": TEST_DATABASE_URL,
        "REDIS_URL": TEST_REDIS_URL,
        "ELASTICSEARCH_URL": TEST_ES_URL,
        "FLUENT_BIT_INGEST_TOKEN": COLLECTOR_TOKEN,
        "FLUENT_BIT_INGEST_USER_ID": "1",
    }
    for name in (
        "app.models.models",
        "app.routers.events",
        "app.rate_limit",
        "app.dependencies",
        "app.auth_utils",
        "app.database",
        "app.redis_client",
        "app.es_client",
        "app.tasks",
        "app.celery_app",
        "app.crud.events",
        "app.crud.user",
        "app.detection.rules",
    ):
        sys.modules.pop(name, None)

    with patch("dotenv.load_dotenv", return_value=False), patch.dict(
        os.environ, env, clear=True
    ), patch("elasticsearch.Elasticsearch", return_value=MagicMock()):
        database = importlib.import_module("app.database")
        models = importlib.import_module("app.models.models")
        events = importlib.import_module("app.routers.events")
        dependencies = importlib.import_module("app.dependencies")
        crud_events = importlib.import_module("app.crud.events")
        auth_utils = importlib.import_module("app.auth_utils")
        detection = importlib.import_module("app.detection.rules")
    return database, models, events, dependencies, crud_events, auth_utils, detection


class TestFluentBitIngestion(unittest.TestCase):
    def setUp(self):
        (
            self.database,
            self.models,
            self.events,
            self.dependencies,
            self.crud_events,
            self.auth_utils,
            self.detection,
        ) = _load_modules()
        self.engine = create_engine(
            "sqlite:///:memory:",
            connect_args={"check_same_thread": False},
            poolclass=StaticPool,
        )
        self.database.Base.metadata.create_all(self.engine)
        self.Session = sessionmaker(bind=self.engine, autoflush=False)
        self.db = self.Session()
        self.collector_owner = self._create_user("collector-owner")
        self.other_user = self._create_user("other-user")

        self.app = FastAPI()
        self.app.include_router(self.events.router)

        def override_db():
            yield self.db

        self.app.dependency_overrides[self.dependencies.get_db] = override_db
        self.client = TestClient(self.app)

    def tearDown(self):
        self.db.close()
        self.engine.dispose()

    def _create_user(self, username):
        user = self.models.User(
            username=username,
            email=f"{username}@example.com",
            hashed_password="not-a-secret",
        )
        self.db.add(user)
        self.db.commit()
        self.db.refresh(user)
        return user

    @property
    def collector_headers(self):
        return {"X-Lighthouse-Ingestion-Token": COLLECTOR_TOKEN}

    def _event(self, cursor="cursor-1", timestamp="2026-12-30T12:00:00Z"):
        return {
            "source": "198.51.100.42",
            "severity": "HIGH",
            "message": "failed_login",
            "timestamp": timestamp,
            "metadata": {
                "event_category": "authentication",
                "event_type": "ssh_authentication_failure",
                "outcome": "failure",
                "hostname": "test-host",
                "source_ip": "198.51.100.42",
                "source_port": 50522,
                "username": "invalid-user",
                "process": "sshd",
                "original_message": "Failed password for invalid user invalid-user "
                "from 198.51.100.42 port 50522 ssh2",
            },
            "idempotency_key": cursor,
            "user_id": self.other_user.id,
        }

    def test_collector_batch_is_owned_and_enters_outbox_pipeline(self):
        first = self._event("cursor-1")
        second = self._event("cursor-2")
        response = self.client.post(
            "/events/ingest",
            headers=self.collector_headers,
            json=[first, second],
        )

        self.assertEqual(response.status_code, 202)
        stored = response.json()
        self.assertEqual(len(stored), 2)
        self.assertEqual({event["user_id"] for event in stored}, {self.collector_owner.id})
        self.assertEqual(stored[0]["metadata"]["username"], "invalid-user")
        self.assertEqual(
            datetime.fromisoformat(stored[0]["timestamp"]).replace(
                tzinfo=timezone.utc
            ),
            datetime(2026, 12, 30, 12, 0, tzinfo=timezone.utc),
        )
        self.assertEqual(
            self.db.query(self.models.Event)
            .filter_by(user_id=self.other_user.id)
            .count(),
            0,
        )
        self.assertEqual(self.db.query(self.models.OutboxMessage).count(), 4)

    def test_successful_ssh_event_is_stored_with_host_metadata(self):
        response = self.client.post(
            "/events/ingest",
            headers=self.collector_headers,
            json={
                "source": "2001:db8::1",
                "severity": "MEDIUM",
                "message": "successful_login",
                "timestamp": "2026-12-30T12:00:00Z",
                "metadata": {
                    "event_category": "authentication",
                    "event_type": "ssh_authentication_success",
                    "outcome": "success",
                    "hostname": "test-host",
                    "source_ip": "2001:db8::1",
                    "source_port": 50523,
                    "username": "alice",
                    "process": "sshd",
                    "original_message": "Accepted publickey for alice from "
                    "2001:db8::1 port 50523 ssh2",
                },
            },
        )

        self.assertEqual(response.status_code, 202)
        event = response.json()
        self.assertEqual(event["severity"], "MEDIUM")
        self.assertEqual(event["message"], "successful_login")
        self.assertEqual(event["metadata"]["outcome"], "success")
        self.assertEqual(event["metadata"]["source_ip"], "2001:db8::1")
        self.assertEqual(event["user_id"], self.collector_owner.id)

    def test_invalid_missing_and_mixed_credentials_are_rejected(self):
        with self.assertLogs("app.dependencies", level="WARNING") as logs:
            invalid = self.client.post(
                "/events/ingest",
                headers={"X-Lighthouse-Ingestion-Token": "wrong-token"},
                json=self._event(),
            )
        missing = self.client.post("/events/ingest", json=self._event())
        mixed = self.client.post(
            "/events/ingest",
            headers={
                **self.collector_headers,
                "Authorization": "Bearer invalid.jwt.token",
            },
            json=self._event(),
        )

        self.assertEqual(invalid.status_code, 401)
        self.assertEqual(missing.status_code, 401)
        self.assertEqual(mixed.status_code, 401)
        self.assertTrue(
            all(
                secret not in line
                for secret in (COLLECTOR_TOKEN, "wrong-token")
                for line in logs.output
            )
        )
        self.assertEqual(self.db.query(self.models.Event).count(), 0)
        collector_read = self.client.get(
            "/events",
            headers=self.collector_headers,
        )
        self.assertEqual(collector_read.status_code, 401)

    def test_collector_configuration_requires_a_long_token_and_owner(self):
        for values in (
            {
                "FLUENT_BIT_INGEST_TOKEN": COLLECTOR_TOKEN,
                "FLUENT_BIT_INGEST_USER_ID": "",
            },
            {
                "FLUENT_BIT_INGEST_TOKEN": "too-short",
                "FLUENT_BIT_INGEST_USER_ID": "1",
            },
            {
                "FLUENT_BIT_INGEST_TOKEN": COLLECTOR_TOKEN,
                "FLUENT_BIT_INGEST_USER_ID": "not-an-id",
            },
        ):
            with self.subTest(values=values), patch.dict(
                os.environ, values, clear=False
            ):
                with self.assertRaises(ValueError):
                    self.dependencies._collector_configuration()

    def test_existing_jwt_ingestion_remains_supported(self):
        token = self.auth_utils.create_access_token(
            {"sub": self.collector_owner.username}
        )
        response = self.client.post(
            "/events/ingest",
            headers={"Authorization": f"Bearer {token}"},
            json=self._event(),
        )

        self.assertEqual(response.status_code, 202)
        self.assertEqual(response.json()["user_id"], self.collector_owner.id)

    def test_existing_required_schema_accepts_missing_optional_fields(self):
        response = self.client.post(
            "/events/ingest",
            headers=self.collector_headers,
            json={
                "source": "test-host",
                "severity": "LOW",
                "message": "legacy-producer-event",
            },
        )

        self.assertEqual(response.status_code, 202)
        self.assertIsNone(response.json()["metadata"])
        self.assertIn("timestamp", response.json())
        self.assertEqual(response.json()["source"], "test-host")

    def test_invalid_timestamps_and_malformed_batches_are_atomic(self):
        naive_timestamp = self.client.post(
            "/events/ingest",
            headers=self.collector_headers,
            json=self._event(timestamp="2026-12-30T12:00:00"),
        )
        malformed_batch = self.client.post(
            "/events/ingest",
            headers=self.collector_headers,
            json=[self._event("cursor-valid"), {**self._event(), "severity": "UNKNOWN"}],
        )

        self.assertEqual(naive_timestamp.status_code, 422)
        self.assertEqual(malformed_batch.status_code, 422)
        self.assertEqual(self.db.query(self.models.Event).count(), 0)

    def test_event_input_lengths_and_metadata_limits_are_validated(self):
        oversized_source = self.client.post(
            "/events/ingest",
            headers=self.collector_headers,
            json={**self._event(), "source": "s" * 101},
        )
        oversized_message = self.client.post(
            "/events/ingest",
            headers=self.collector_headers,
            json={**self._event(), "message": "m" * 1001},
        )
        oversized_metadata = self.client.post(
            "/events/ingest",
            headers=self.collector_headers,
            json={
                **self._event(),
                "metadata": {"original_message": "x" * (64 * 1024)},
            },
        )
        deeply_nested = {}
        nested_cursor = deeply_nested
        for _ in range(16):
            nested_cursor["child"] = {}
            nested_cursor = nested_cursor["child"]
        overly_deep_metadata = self.client.post(
            "/events/ingest",
            headers=self.collector_headers,
            json={**self._event(), "metadata": deeply_nested},
        )

        self.assertEqual(oversized_source.status_code, 422)
        self.assertEqual(oversized_message.status_code, 422)
        self.assertEqual(oversized_metadata.status_code, 422)
        self.assertEqual(overly_deep_metadata.status_code, 422)
        self.assertEqual(self.db.query(self.models.Event).count(), 0)

        valid_metadata = self.client.post(
            "/events/ingest",
            headers=self.collector_headers,
            json={
                **self._event(),
                "metadata": {
                    "nested": [{"key": "value", "count": 2, "success": True}]
                },
            },
        )
        self.assertEqual(valid_metadata.status_code, 202)

    def test_retried_delivery_is_idempotent_per_owner(self):
        payload = self._event("stable-journal-cursor")
        first = self.client.post(
            "/events/ingest",
            headers=self.collector_headers,
            json=payload,
        )
        retry = self.client.post(
            "/events/ingest",
            headers=self.collector_headers,
            json=payload,
        )

        self.assertEqual(first.status_code, 202)
        self.assertEqual(retry.status_code, 202)
        self.assertEqual(first.json()["id"], retry.json()["id"])
        self.assertEqual(self.db.query(self.models.Event).count(), 1)
        self.assertEqual(self.db.query(self.models.OutboxMessage).count(), 2)

        other_event = self.crud_events.create_event(
            db=self.db,
            source=payload["source"],
            severity=payload["severity"],
            message=payload["message"],
            user_id=self.other_user.id,
            idempotency_key=payload["idempotency_key"],
        )
        self.assertEqual(other_event.user_id, self.other_user.id)
        self.assertEqual(self.db.query(self.models.Event).count(), 2)

    def test_idempotency_index_is_unique_per_event_owner(self):
        indexes = {
            index.name: index
            for index in self.models.Event.__table__.indexes
        }
        index = indexes["uq_events_user_id_idempotency_key"]

        self.assertTrue(index.unique)
        self.assertEqual(
            [column.name for column in index.columns],
            ["user_id", "idempotency_key"],
        )

    def test_ssh_failure_records_trigger_existing_brute_force_rule(self):
        events = [
            self.crud_events.create_event(
                db=self.db,
                source="198.51.100.42",
                severity="HIGH",
                message="failed_login",
                user_id=self.collector_owner.id,
                metadata={"event_type": "ssh_authentication_failure"},
                idempotency_key=f"failure-{attempt}",
            )
            for attempt in range(11)
        ]

        alerts = self.detection.run_all_rules(self.db, events[-1])

        self.assertEqual(len(alerts), 1)
        self.assertEqual(alerts[0].alert_type, self.models.AlertType.BRUTE_FORCE)
        self.assertEqual(alerts[0].user_id, self.collector_owner.id)


if __name__ == "__main__":
    unittest.main()
