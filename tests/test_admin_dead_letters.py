import importlib
import os
import sys
import unittest
from unittest.mock import patch

from fastapi import FastAPI
from fastapi.testclient import TestClient
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker
from sqlalchemy.pool import StaticPool


def load_modules():
    env = {
        "JWT_SECRET_KEY": "stage5-test-secret-key-long-enough-for-validation",
        "JWT_ALGORITHM": "HS256",
        "ACCESS_TOKEN_EXPIRE_MINUTES": "15",
        "DATABASE_URL": "postgresql://test:test@localhost/test",
        "REDIS_URL": "redis://localhost:6379/0",
        "ELASTICSEARCH_URL": "http://localhost:9200",
    }
    for name in (
        "app.models.models",
        "app.database",
        "app.reliability",
        "app.crud.dead_letters",
        "app.dependencies",
        "app.routers.admin",
    ):
        sys.modules.pop(name, None)

    with patch("dotenv.load_dotenv", return_value=False), patch.dict(
        os.environ, env, clear=True
    ):
        database = importlib.import_module("app.database")
        models = importlib.import_module("app.models.models")
        crud = importlib.import_module("app.crud.events")
        admin_crud = importlib.import_module("app.crud.dead_letters")
        dependencies = importlib.import_module("app.dependencies")
        router = importlib.import_module("app.routers.admin")
    return database, models, crud, admin_crud, dependencies, router


class TestAdminDeadLetters(unittest.TestCase):
    def setUp(self):
        (
            self.database,
            self.models,
            self.event_crud,
            self.admin_crud,
            self.dependencies,
            self.admin_router,
        ) = load_modules()
        self.engine = create_engine(
            "sqlite:///:memory:",
            connect_args={"check_same_thread": False},
            poolclass=StaticPool,
        )
        self.database.Base.metadata.create_all(self.engine)
        self.Session = sessionmaker(bind=self.engine, autoflush=False)
        self.db = self.Session()
        self.operator = self.models.User(
            username="stage5-operator",
            email="operator@example.com",
            hashed_password="not-a-secret",
            is_admin=True,
        )
        self.user = self.models.User(
            username="ordinary-user",
            email="ordinary@example.com",
            hashed_password="not-a-secret",
        )
        self.db.add_all([self.operator, self.user])
        self.db.commit()
        self.db.refresh(self.operator)
        self.db.refresh(self.user)

        app = FastAPI()
        app.include_router(self.admin_router.router)

        def db_override():
            yield self.db

        app.dependency_overrides[self.dependencies.get_db] = db_override
        self.app = app
        self.client = TestClient(app)

    def tearDown(self):
        self.client.close()
        self.db.close()
        self.engine.dispose()

    def _create_dead_letter_event(self):
        event = self.event_crud.create_event(
            self.db,
            source="dead-letter-source",
            severity="HIGH",
            message="test event",
            user_id=self.user.id,
        )
        event.processing_status = "DEAD_LETTER"
        event.processing_attempts = 5
        event.processing_attempts_total = 5
        event.last_processing_error = "token=do-not-return"
        process_message = (
            self.db.query(self.models.OutboxMessage)
            .filter_by(event_id=event.id, kind="PROCESS_EVENT")
            .one()
        )
        process_message.status = "DEAD_LETTER"
        process_message.attempt_count = 5
        process_message.last_error = "password=do-not-return"
        self.db.commit()
        return event, process_message

    def test_normal_user_cannot_inspect_or_redrive_dead_letters(self):
        self._create_dead_letter_event()
        self.app.dependency_overrides[
            self.dependencies.get_current_user
        ] = lambda: self.user

        response = self.client.get("/admin/dead-letters")
        self.assertEqual(response.status_code, 403)
        response = self.client.post("/admin/dead-letters/events/1/redrive")
        self.assertEqual(response.status_code, 403)

    def test_dead_letter_inspection_requires_authentication(self):
        response = self.client.get("/admin/dead-letters")
        self.assertEqual(response.status_code, 401)

    def test_operator_inspection_redacts_errors_and_redrive_is_audited_once(self):
        event, process_message = self._create_dead_letter_event()
        self.app.dependency_overrides[
            self.dependencies.get_current_user
        ] = lambda: self.operator

        response = self.client.get("/admin/dead-letters")
        self.assertEqual(response.status_code, 200)
        body = response.json()
        self.assertEqual(body["events"][0]["event_id"], event.id)
        self.assertNotIn("do-not-return", str(body))

        response = self.client.post(
            f"/admin/dead-letters/events/{event.id}/redrive"
        )
        self.assertEqual(response.status_code, 202)
        self.db.refresh(event)
        self.db.refresh(process_message)
        self.assertEqual(event.processing_status, "PENDING")
        self.assertEqual(event.processing_attempts, 0)
        self.assertEqual(event.processing_attempts_total, 5)
        self.assertEqual(process_message.status, "PENDING")
        self.assertEqual(process_message.attempt_count, 0)
        audit = self.db.query(self.models.EventRedrive).one()
        self.assertEqual(audit.actor_user_id, self.operator.id)
        self.assertEqual(audit.actor_username, self.operator.username)
        self.assertEqual(audit.prior_processing_attempts, 5)
        self.assertEqual(audit.prior_outbox_attempts, 5)

        duplicate = self.client.post(
            f"/admin/dead-letters/events/{event.id}/redrive"
        )
        self.assertEqual(duplicate.status_code, 409)
        self.assertEqual(self.db.query(self.models.EventRedrive).count(), 1)

    def test_outbox_redrive_resets_only_that_dead_letter_side_effect(self):
        event, process_message = self._create_dead_letter_event()
        publish_message = (
            self.db.query(self.models.OutboxMessage)
            .filter_by(event_id=event.id, kind="PUBLISH_EVENT")
            .one()
        )
        publish_message.status = "DEAD_LETTER"
        publish_message.attempt_count = 4
        self.db.commit()

        result = self.admin_crud.redrive_dead_letter_outbox(
            self.db,
            publish_message.id,
            self.operator.id,
            self.operator.username,
        )
        self.db.refresh(event)
        self.db.refresh(process_message)
        self.assertEqual(result.status, "PENDING")
        self.assertEqual(result.attempt_count, 0)
        self.assertEqual(event.processing_status, "DEAD_LETTER")
        self.assertEqual(process_message.status, "DEAD_LETTER")
        audit = self.db.query(self.models.EventRedrive).one()
        self.assertEqual(audit.outbox_message_id, publish_message.id)
        self.assertEqual(audit.prior_outbox_attempts, 4)

    def test_eventless_api_alert_outbox_redrive_is_audited(self):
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
            status="DEAD_LETTER",
            attempt_count=4,
        )
        self.db.add(message)
        self.db.commit()

        result = self.admin_crud.redrive_dead_letter_outbox(
            self.db,
            message.id,
            self.operator.id,
            self.operator.username,
        )

        self.assertEqual(result.status, "PENDING")
        self.assertEqual(result.attempt_count, 0)
        audit = self.db.query(self.models.EventRedrive).one()
        self.assertIsNone(audit.event_id)
        self.assertEqual(audit.outbox_message_id, message.id)
        self.assertEqual(audit.prior_processing_attempts, 0)
        self.assertEqual(audit.prior_outbox_attempts, 4)


if __name__ == "__main__":
    unittest.main()
