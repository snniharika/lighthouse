import importlib
import io
import logging
import os
import sys
import unittest
from unittest.mock import MagicMock
from unittest.mock import patch

from fastapi import FastAPI
from fastapi.testclient import TestClient
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker
from sqlalchemy.pool import StaticPool
from slowapi.middleware import SlowAPIMiddleware


TEST_SECRET = "K9x!mP2vQ7rT4wZ8bN1cF6hJ3kL5nR0s"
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
    }
    for name in (
        "app.models.models",
        "app.crud.authentication_attempts",
        "app.crud.alerts",
        "app.detection.rules",
        "app.tasks",
        "app.routers.auth",
        "app.rate_limit",
        "app.dependencies",
        "app.auth_utils",
        "app.database",
        "app.redis_client",
        "app.es_client",
        "app.celery_app",
        "app.reliability",
    ):
        sys.modules.pop(name, None)

    with patch("dotenv.load_dotenv", return_value=False), patch.dict(
        os.environ, env, clear=True
    ), patch("elasticsearch.Elasticsearch", return_value=MagicMock()):
        database = importlib.import_module("app.database")
        models = importlib.import_module("app.models.models")
        attempts = importlib.import_module("app.crud.authentication_attempts")
        auth = importlib.import_module("app.routers.auth")
        tasks = importlib.import_module("app.tasks")
    return database, models, attempts, auth, tasks


class TestAuthenticationEvents(unittest.TestCase):
    def setUp(self):
        (
            self.database,
            self.models,
            self.attempts,
            self.auth,
            self.tasks,
        ) = _load_modules()
        self.engine = create_engine(
            "sqlite:///:memory:",
            connect_args={"check_same_thread": False},
            poolclass=StaticPool,
        )
        self.database.Base.metadata.create_all(self.engine)
        self.Session = sessionmaker(bind=self.engine, autoflush=False)
        self.tasks.SessionLocal = self.Session

        with self.Session() as db:
            self.alice = self.models.User(
                username="alice",
                email="alice@example.test",
                hashed_password="test-hash",
            )
            self.bob = self.models.User(
                username="bob",
                email="bob@example.test",
                hashed_password="test-hash",
            )
            db.add_all([self.alice, self.bob])
            db.commit()
            db.refresh(self.alice)
            db.refresh(self.bob)
            self.alice_id = self.alice.id
            self.bob_id = self.bob.id

        self.app = FastAPI()
        self.app.include_router(self.auth.router)
        self.app.state.limiter = self.auth.limiter
        self.app.add_middleware(SlowAPIMiddleware)

        def override_db():
            with self.Session() as db:
                yield db

        from app.dependencies import get_db

        self.app.dependency_overrides[get_db] = override_db
        self.auth.limiter._storage.reset()

    def tearDown(self):
        self.engine.dispose()

    def client(self, ip="198.51.100.10"):
        return TestClient(self.app, client=(ip, 12345))

    def _record_attempts(self, user_id, source, count, outcome="FAILURE"):
        with self.Session() as db:
            return [
                self.attempts.record_authentication_attempt(
                    db,
                    source=source,
                    outcome=outcome,
                    user_id=user_id,
                )
                for _ in range(count)
            ]

    def _process(self, attempt):
        self.tasks._process_authentication_attempt(attempt.id)

    def _alerts(self, alert_type=None):
        with self.Session() as db:
            query = db.query(self.models.Alert)
            if alert_type is not None:
                query = query.filter_by(alert_type=alert_type)
            return query.all()

    def test_existing_user_wrong_password_records_normalized_event_atomically(self):
        client = self.client("198.51.100.11")
        log_output = io.StringIO()
        log_handler = logging.StreamHandler(log_output)
        root_logger = logging.getLogger()
        root_logger.addHandler(log_handler)
        with patch.object(self.auth, "verify_password", return_value=False):
            try:
                response = client.post(
                    "/auth/login",
                    data={"username": "alice", "password": "do-not-store-this"},
                )
            finally:
                root_logger.removeHandler(log_handler)

        self.assertEqual(response.status_code, 401)
        self.assertNotIn("do-not-store-this", log_output.getvalue())
        with self.Session() as db:
            event = db.query(self.models.Event).one()
            attempt = db.query(self.models.AuthenticationAttempt).one()
            self.assertEqual(event.message, "failed_login")
            self.assertEqual(event.source, "198.51.100.11")
            self.assertEqual(event.user_id, self.alice_id)
            self.assertEqual(event.event_metadata["outcome"], "failure")
            self.assertNotIn("do-not-store-this", str(event.event_metadata))
            self.assertNotIn("alice", str(event.event_metadata))
            self.assertEqual(attempt.user_id, self.alice_id)
            self.assertEqual(attempt.outcome, "FAILURE")
            self.assertFalse(hasattr(attempt, "username"))
            self.assertFalse(hasattr(attempt, "password"))
            self.assertEqual(
                {
                    row.kind
                    for row in db.query(self.models.OutboxMessage)
                    .filter(self.models.OutboxMessage.event_id == event.id)
                    .all()
                },
                {"PROCESS_EVENT", "PUBLISH_EVENT"},
            )
            self.assertEqual(
                db.query(self.models.OutboxMessage)
                .filter_by(
                    authentication_attempt_id=attempt.id,
                    kind="PROCESS_AUTH_ATTEMPT",
                )
                .count(),
                1,
            )
        client.close()

    def test_unknown_username_is_recorded_without_assigning_an_event_owner(self):
        client = self.client()
        response = client.post(
            "/auth/login",
            data={"username": "does-not-exist", "password": "not-stored"},
        )
        self.assertEqual(response.status_code, 401)
        with self.Session() as db:
            self.assertEqual(db.query(self.models.Event).count(), 0)
            attempt = db.query(self.models.AuthenticationAttempt).one()
            self.assertIsNone(attempt.user_id)
            self.assertEqual(attempt.source, "198.51.100.10")
            self.assertEqual(attempt.outcome, "FAILURE")
            self.assertEqual(
                db.query(self.models.OutboxMessage)
                .filter_by(
                    authentication_attempt_id=attempt.id,
                    kind="PROCESS_AUTH_ATTEMPT",
                )
                .count(),
                1,
            )
        client.close()

    def test_successful_login_records_success_event_and_returns_jwt(self):
        client = self.client()
        with patch.object(self.auth, "verify_password", return_value=True):
            response = client.post(
                "/auth/login",
                data={"username": "alice", "password": "do-not-store-this"},
            )

        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.json()["token_type"], "bearer")
        with self.Session() as db:
            event = db.query(self.models.Event).one()
            attempt = db.query(self.models.AuthenticationAttempt).one()
            self.assertEqual(event.message, "successful_login")
            self.assertEqual(event.user_id, self.alice_id)
            self.assertEqual(event.event_metadata["outcome"], "success")
            self.assertNotIn("do-not-store-this", str(event.event_metadata))
            self.assertEqual(attempt.outcome, "SUCCESS")
        client.close()

    def test_existing_login_rate_limit_still_returns_429(self):
        client = self.client()
        with patch.object(self.auth, "verify_password", return_value=False):
            responses = [
                client.post(
                    "/auth/login",
                    data={"username": "missing", "password": "not-stored"},
                )
                for _ in range(16)
            ]
        self.assertEqual(
            [response.status_code for response in responses[:15]],
            [401] * 15,
        )
        self.assertEqual(responses[15].status_code, 429)
        with self.Session() as db:
            self.assertEqual(
                db.query(self.models.AuthenticationAttempt).count(),
                15,
            )
        client.close()

    def test_eleven_login_failures_reach_brute_force_detection(self):
        client = self.client()
        with patch.object(self.auth, "verify_password", return_value=False):
            responses = [
                client.post(
                    "/auth/login",
                    data={"username": "alice", "password": "not-stored"},
                )
                for _ in range(11)
            ]
        self.assertEqual([response.status_code for response in responses], [401] * 11)
        with self.Session() as db:
            attempt_id = (
                db.query(self.models.AuthenticationAttempt.id)
                .filter_by(user_id=self.alice_id, outcome="FAILURE")
                .order_by(self.models.AuthenticationAttempt.id.desc())
                .first()[0]
            )
        self.tasks._process_authentication_attempt(attempt_id)
        alerts = self._alerts(self.models.AlertType.BRUTE_FORCE)
        self.assertEqual(len(alerts), 1)
        self.assertEqual(alerts[0].user_id, self.alice_id)
        self.assertEqual(alerts[0].severity, self.models.AlertSeverity.HIGH)
        client.close()

    def test_authentication_outbox_failure_rolls_back_attempt_and_event(self):
        def fail_commit(_session):
            raise RuntimeError("controlled database failure")

        from sqlalchemy import event as sqlalchemy_event

        sqlalchemy_event.listen(self.Session, "before_commit", fail_commit)
        client = self.client()
        try:
            with patch.object(self.auth, "verify_password", return_value=False):
                try:
                    response = client.post(
                        "/auth/login",
                        data={"username": "alice", "password": "not-stored"},
                    )
                except Exception as error:
                    self.assertIn("controlled database failure", str(error))
                else:
                    self.assertEqual(response.status_code, 500)
        finally:
            sqlalchemy_event.remove(self.Session, "before_commit", fail_commit)

        with self.Session() as db:
            self.assertEqual(db.query(self.models.Event).count(), 0)
            self.assertEqual(db.query(self.models.AuthenticationAttempt).count(), 0)
            self.assertEqual(db.query(self.models.OutboxMessage).count(), 0)
        client.close()

    def test_brute_force_requires_11_attempts_and_deduplicates_open_alert(self):
        attempts = self._record_attempts(
            self.alice_id, "198.51.100.20", 10
        )
        self._process(attempts[-1])
        self.assertEqual(self._alerts(self.models.AlertType.BRUTE_FORCE), [])

        eleventh = self._record_attempts(
            self.alice_id, "198.51.100.20", 1
        )[0]
        self._process(eleventh)
        self.assertEqual(len(self._alerts(self.models.AlertType.BRUTE_FORCE)), 1)

        twelfth = self._record_attempts(
            self.alice_id, "198.51.100.20", 1
        )[0]
        self._process(twelfth)
        alerts = self._alerts(self.models.AlertType.BRUTE_FORCE)
        self.assertEqual(len(alerts), 1)
        self.assertEqual(alerts[0].severity, self.models.AlertSeverity.HIGH)
        self.assertEqual(alerts[0].user_id, self.alice_id)

    def test_unknown_username_brute_force_alert_is_unowned_and_outboxed(self):
        attempts = self._record_attempts(None, "198.51.100.30", 11)
        self._process(attempts[-1])
        alerts = self._alerts(self.models.AlertType.BRUTE_FORCE)
        self.assertEqual(len(alerts), 1)
        self.assertIsNone(alerts[0].user_id)
        self.assertIn("Unknown-username", alerts[0].description)
        with self.Session() as db:
            self.assertEqual(
                db.query(self.models.OutboxMessage)
                .filter_by(alert_id=alerts[0].id, kind="PUBLISH_ALERT")
                .count(),
                1,
            )

    def test_different_ips_and_users_do_not_combine_attempt_counts(self):
        self._record_attempts(self.alice_id, "198.51.100.40", 10)
        self._record_attempts(self.alice_id, "198.51.100.41", 1)
        self._record_attempts(self.bob_id, "198.51.100.40", 1)
        self.assertEqual(self._alerts(self.models.AlertType.BRUTE_FORCE), [])

    def test_success_after_50_failures_triggers_suspicious_auth_alert(self):
        self._record_attempts(self.alice_id, "198.51.100.50", 50)
        success = self._record_attempts(
            self.alice_id,
            "198.51.100.50",
            1,
            outcome="SUCCESS",
        )[0]
        self._process(success)
        alerts = self._alerts(self.models.AlertType.SUSPICIOUS_AUTH)
        self.assertEqual(len(alerts), 1)
        self.assertEqual(alerts[0].severity, self.models.AlertSeverity.CRITICAL)
        self.assertEqual(alerts[0].user_id, self.alice_id)


if __name__ == "__main__":
    unittest.main()
