import importlib
import os
import sys
import unittest
from datetime import datetime
from datetime import timezone
from types import SimpleNamespace
from unittest.mock import MagicMock
from unittest.mock import patch

from fastapi import FastAPI
from fastapi.testclient import TestClient
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker
from sqlalchemy.pool import StaticPool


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
        "app.crud.alerts",
        "app.routers.alerts",
        "app.dependencies",
        "app.auth_utils",
        "app.database",
        "app.redis_client",
        "app.es_client",
        "app.api_abuse",
    ):
        sys.modules.pop(name, None)

    with patch("dotenv.load_dotenv", return_value=False), patch.dict(
        os.environ, env, clear=True
    ), patch("elasticsearch.Elasticsearch", return_value=MagicMock()):
        database = importlib.import_module("app.database")
        models = importlib.import_module("app.models.models")
        router = importlib.import_module("app.routers.alerts")
        dependencies = importlib.import_module("app.dependencies")
    return database, models, router, dependencies


class TestAlertFiltering(unittest.TestCase):
    def setUp(self):
        self.database, self.models, self.router, self.dependencies = _load_modules()
        self.engine = create_engine(
            "sqlite:///:memory:",
            connect_args={"check_same_thread": False},
            poolclass=StaticPool,
        )
        self.database.Base.metadata.create_all(self.engine)
        self.Session = sessionmaker(bind=self.engine, autoflush=False)
        with self.Session() as db:
            self.alice = self._user(db, "alice", False)
            self.bob = self._user(db, "bob", False)
            self.admin = self._user(db, "admin", True)
            self.alice_alerts = [
                self._alert(
                    db,
                    self.alice.id,
                    "BRUTE_FORCE",
                    "HIGH",
                    False,
                    datetime(2026, 12, 1, 23, 59, tzinfo=timezone.utc),
                    "alice-1",
                ),
                self._alert(
                    db,
                    self.alice.id,
                    "API_ABUSE",
                    "MEDIUM",
                    True,
                    datetime(2026, 12, 2, 0, 0, tzinfo=timezone.utc),
                    "alice-2",
                ),
                self._alert(
                    db,
                    self.alice.id,
                    "SUSPICIOUS_AUTH",
                    "CRITICAL",
                    False,
                    datetime(2026, 12, 2, 23, 59, tzinfo=timezone.utc),
                    "alice-3",
                ),
            ]
            self._alert(
                db,
                self.bob.id,
                "API_ABUSE",
                "HIGH",
                False,
                datetime(2026, 12, 2, 12, 0, tzinfo=timezone.utc),
                "bob-alert",
            )
            self.global_alert = self._alert(
                db,
                None,
                "BRUTE_FORCE",
                "HIGH",
                False,
                datetime(2026, 12, 2, 12, 0, tzinfo=timezone.utc),
                "system-alert",
            )
            db.commit()
            self.alice_id = self.alice.id
            self.bob_id = self.bob.id
            self.admin_id = self.admin.id
            self.global_alert_id = self.global_alert.id

        self.app = FastAPI()
        self.app.include_router(self.router.router)

        def override_db():
            with self.Session() as db:
                yield db

        self.app.dependency_overrides[self.dependencies.get_db] = override_db
        self.current_user = SimpleNamespace(id=self.alice_id, is_admin=False)
        self.app.dependency_overrides[self.dependencies.get_current_user] = (
            lambda: self.current_user
        )
        self.client = TestClient(self.app)

    def tearDown(self):
        self.client.close()
        self.engine.dispose()

    def _user(self, db, username, is_admin):
        user = self.models.User(
            username=username,
            email=f"{username}@example.test",
            hashed_password="test-hash",
            is_admin=is_admin,
        )
        db.add(user)
        db.flush()
        return user

    def _alert(self, db, user_id, alert_type, severity, resolved, created_at, source):
        alert = self.models.Alert(
            user_id=user_id,
            alert_type=self.models.AlertType[alert_type],
            severity=self.models.AlertSeverity[severity],
            resolved=resolved,
            created_at=created_at,
            source_identifier=source,
            description=source,
        )
        db.add(alert)
        db.flush()
        return alert

    def test_each_filter_and_date_boundaries(self):
        self.assertEqual(
            [row["source_identifier"] for row in self.client.get(
                "/alerts", params={"alert_type": "API_ABUSE"}
            ).json()],
            ["alice-2"],
        )
        self.assertEqual(
            [row["source_identifier"] for row in self.client.get(
                "/alerts", params={"severity": "CRITICAL"}
            ).json()],
            ["alice-3"],
        )
        self.assertEqual(
            [row["source_identifier"] for row in self.client.get(
                "/alerts", params={"status": "OPEN"}
            ).json()],
            ["alice-3", "alice-1"],
        )
        self.assertEqual(
            [row["source_identifier"] for row in self.client.get(
                "/alerts", params={"status": "RESOLVED"}
            ).json()],
            ["alice-2"],
        )
        day = self.client.get(
            "/alerts",
            params={"start_date": "2026-12-02", "end_date": "2026-12-02"},
        )
        self.assertEqual(
            {row["source_identifier"] for row in day.json()},
            {"alice-2", "alice-3"},
        )

    def test_maximum_end_date_does_not_overflow(self):
        response = self.client.get(
            "/alerts",
            params={"end_date": "9999-12-31"},
        )

        self.assertEqual(response.status_code, 200)
        self.assertEqual(
            {row["source_identifier"] for row in response.json()},
            {"alice-1", "alice-2", "alice-3"},
        )
        
    def test_multiple_filters_no_matches_and_pagination(self):
        combined = self.client.get(
            "/alerts",
            params={
                "alert_type": "API_ABUSE",
                "severity": "MEDIUM",
                "status": "RESOLVED",
                "start_date": "2026-12-02",
                "end_date": "2026-12-02",
            },
        )
        self.assertEqual(combined.status_code, 200)
        self.assertEqual(
            [row["source_identifier"] for row in combined.json()],
            ["alice-2"],
        )

        no_match = self.client.get(
            "/alerts",
            params={"alert_type": "API_ABUSE", "severity": "CRITICAL"},
        )
        self.assertEqual(no_match.json(), [])

        page = self.client.get(
            "/alerts",
            params={"start_date": "2026-12-02", "skip": 1, "limit": 1},
        )
        self.assertEqual(page.status_code, 200)
        self.assertEqual(len(page.json()), 1)
        self.assertEqual(page.json()[0]["source_identifier"], "alice-2")

    def test_invalid_values_and_reversed_date_range_return_422(self):
        for params in (
            {"alert_type": "UNKNOWN"},
            {"severity": "URGENT"},
            {"status": "PENDING"},
            {"start_date": "not-a-date"},
            {"end_date": "2026-02-30"},
            {"start_date": "2026-12-03", "end_date": "2026-12-02"},
        ):
            with self.subTest(params=params):
                self.assertEqual(
                    self.client.get("/alerts", params=params).status_code,
                    422,
                )

    def test_cross_user_and_global_alerts_are_admin_only(self):
        response = self.client.get("/alerts")
        listed = {row["source_identifier"] for row in response.json()}
        self.assertEqual(listed, {"alice-1", "alice-2", "alice-3"})

        self.current_user = SimpleNamespace(id=self.bob_id, is_admin=False)
        bob_rows = self.client.get("/alerts").json()
        self.assertEqual(
            {row["source_identifier"] for row in bob_rows},
            {"bob-alert"},
        )

        self.current_user = SimpleNamespace(id=self.admin_id, is_admin=True)
        admin_rows = self.client.get("/alerts").json()
        self.assertIn("system-alert", {row["source_identifier"] for row in admin_rows})
        self.assertNotIn("alice-1", {row["source_identifier"] for row in admin_rows})
        self.assertEqual(
            self.client.get(f"/alerts/{self.global_alert_id}").status_code,
            200,
        )
        self.assertEqual(
            self.client.patch(
                f"/alerts/{self.global_alert_id}/resolve"
            ).status_code,
            200,
        )


if __name__ == "__main__":
    unittest.main()
