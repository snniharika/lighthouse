import importlib
import os
import sys
import unittest
from datetime import datetime, timedelta, timezone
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
        "app.routers.events",
        "app.rate_limit",
        "app.dependencies",
        "app.auth_utils",
        "app.database",
        "app.redis_client",
        "app.es_client",
        "app.tasks",
        "app.celery_app",
    ):
        sys.modules.pop(name, None)

    with patch("dotenv.load_dotenv", return_value=False), patch.dict(
        os.environ, env, clear=True
    ), patch("elasticsearch.Elasticsearch", return_value=MagicMock()):
        database = importlib.import_module("app.database")
        models = importlib.import_module("app.models.models")
        events = importlib.import_module("app.routers.events")
        dependencies = importlib.import_module("app.dependencies")
    return database, models, events, dependencies


class TestEventOwnership(unittest.TestCase):
    def setUp(self):
        self.database, self.models, self.events, self.dependencies = _load_modules()
        self.engine = create_engine(
            "sqlite:///:memory:",
            connect_args={"check_same_thread": False},
            poolclass=StaticPool,
        )
        self.database.Base.metadata.create_all(self.engine)
        self.Session = sessionmaker(bind=self.engine, autocommit=False, autoflush=False)
        self.db = self.Session()
        self.alice = self.models.User(
            username="alice",
            email="alice@example.com",
            hashed_password="hashed",
        )
        self.bob = self.models.User(
            username="bob",
            email="bob@example.com",
            hashed_password="hashed",
        )
        self.db.add_all([self.alice, self.bob])
        self.db.commit()
        self.db.refresh(self.alice)
        self.db.refresh(self.bob)

        self.app = FastAPI()
        self.app.include_router(self.events.router)
        self.app.dependency_overrides[self.dependencies.get_db] = lambda: self.db
        self.app.dependency_overrides[self.dependencies.get_current_user] = (
            lambda: self.alice
        )
        self.client = TestClient(self.app)

    def tearDown(self):
        self.db.close()
        self.engine.dispose()

    def _create_event(self, user_id: int, source: str):
        event = self.models.Event(
            user_id=user_id,
            source=source,
            severity="HIGH",
            message="failed_login",
        )
        self.db.add(event)
        self.db.commit()
        self.db.refresh(event)
        return event

    def test_event_lookup_returns_owned_event(self):
        event = self._create_event(self.alice.id, "alice-source")

        response = self.client.get(f"/events/{event.id}")

        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.json()["id"], event.id)

    def test_other_users_event_and_missing_event_have_same_404(self):
        other_event = self._create_event(self.bob.id, "bob-source")

        other_response = self.client.get(f"/events/{other_event.id}")
        missing_response = self.client.get("/events/999999")

        self.assertEqual(other_response.status_code, 404)
        self.assertEqual(missing_response.status_code, 404)
        self.assertEqual(other_response.json(), missing_response.json())

    def test_event_list_contains_only_authenticated_users_events(self):
        own_event = self._create_event(self.alice.id, "alice-source")
        self._create_event(self.bob.id, "bob-source")

        response = self.client.get("/events")

        self.assertEqual(response.status_code, 200)
        self.assertEqual([item["id"] for item in response.json()], [own_event.id])

    def test_event_list_pagination_is_bounded_and_tenant_scoped(self):
        now = datetime.now(timezone.utc)
        own_events = []
        for offset in range(3):
            event = self.models.Event(
                user_id=self.alice.id,
                source="alice-source",
                severity="HIGH",
                message=f"event-{offset}",
                timestamp=now - timedelta(seconds=offset),
            )
            own_events.append(event)
        other_event = self.models.Event(
            user_id=self.bob.id,
            source="bob-source",
            severity="HIGH",
            message="other-tenant",
            timestamp=now + timedelta(seconds=1),
        )
        self.db.add_all([*own_events, other_event])
        self.db.commit()

        response = self.client.get("/events", params={"skip": 1, "limit": 1})
        self.assertEqual(response.status_code, 200)
        self.assertEqual([event["message"] for event in response.json()], ["event-1"])
        self.assertEqual(
            self.client.get("/events", params={"skip": -1}).status_code, 422
        )
        self.assertEqual(
            self.client.get("/events", params={"limit": 101}).status_code, 422
        )

    def test_event_endpoints_require_authentication(self):
        self.app.dependency_overrides.pop(self.dependencies.get_current_user)

        list_response = self.client.get("/events")
        lookup_response = self.client.get("/events/1")

        self.assertEqual(list_response.status_code, 401)
        self.assertEqual(lookup_response.status_code, 401)


if __name__ == "__main__":
    unittest.main()
