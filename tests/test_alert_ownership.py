from datetime import datetime
from datetime import timezone
import importlib
import importlib.util
import os
from pathlib import Path
import sqlite3
import sys
import types
import unittest
from unittest.mock import AsyncMock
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

MIGRATION_PATH = (
    Path(__file__).resolve().parent.parent
    / "alembic"
    / "versions"
    / "e7b2a9d14f0c_add_user_id_to_alerts.py"
)


def _load_app_modules():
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
        "app.detection.rules",
        "app.tasks",
        "app.routers.alerts",
        "app.dependencies",
        "app.auth_utils",
        "app.database",
        "app.redis_client",
        "app.es_client",
        "app.celery_app",
    ):
        sys.modules.pop(name, None)

    mock_es = MagicMock()
    with patch("dotenv.load_dotenv", return_value=False), patch.dict(
        os.environ, env, clear=True
    ), patch("elasticsearch.Elasticsearch", return_value=mock_es):
        database = importlib.import_module("app.database")
        models = importlib.import_module("app.models.models")
        crud_alerts = importlib.import_module("app.crud.alerts")
        rules = importlib.import_module("app.detection.rules")
        tasks = importlib.import_module("app.tasks")
        router_alerts = importlib.import_module("app.routers.alerts")
        deps = importlib.import_module("app.dependencies")
    return database, models, crud_alerts, rules, tasks, router_alerts, deps


def _load_migration_module():
    spec = importlib.util.spec_from_file_location(
        "migration_e7b2a9d14f0c", MIGRATION_PATH
    )
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


class TestAlertOwnershipAndDetection(unittest.TestCase):
    def setUp(self):
        (
            self.database,
            self.models,
            self.crud_alerts,
            self.rules,
            self.tasks,
            self.router_alerts,
            self.deps,
        ) = _load_app_modules()

        self.engine = create_engine(
            "sqlite:///:memory:",
            connect_args={"check_same_thread": False},
            poolclass=StaticPool,
        )
        self.database.Base.metadata.create_all(self.engine)
        self.Session = sessionmaker(bind=self.engine, autocommit=False, autoflush=False)
        self.db = self.Session()

        self.user_a = self.models.User(
            username="alice", email="alice@example.com", hashed_password="h1"
        )
        self.user_b = self.models.User(
            username="bob", email="bob@example.com", hashed_password="h2"
        )
        self.db.add_all([self.user_a, self.user_b])
        self.db.commit()
        self.db.refresh(self.user_a)
        self.db.refresh(self.user_b)

    def tearDown(self):
        self.db.close()
        self.engine.dispose()

    def _add_events(self, user_id: int, source: str, message: str, count: int):
        now = datetime.now(timezone.utc)
        last_event = None
        for _ in range(count):
            last_event = self.models.Event(
                user_id=user_id,
                source=source,
                severity="HIGH",
                message=message,
                timestamp=now,
            )
            self.db.add(last_event)
        self.db.commit()
        self.db.refresh(last_event)
        return last_event

    # --- Model & migration ---

    def test_alert_model_supports_nullable_indexed_user_id_fk(self):
        col = self.models.Alert.__table__.c.user_id
        self.assertTrue(col.nullable)
        self.assertTrue(col.index)
        fk_targets = {fk.target_fullname for fk in col.foreign_keys}
        self.assertEqual(fk_targets, {"users.id"})

        legacy = self.models.Alert(
            user_id=None,
            alert_type=self.models.AlertType.BRUTE_FORCE,
            severity=self.models.AlertSeverity.HIGH,
            source_identifier="legacy-src",
            description="legacy",
        )
        self.db.add(legacy)
        self.db.commit()
        self.db.refresh(legacy)
        self.assertIsNone(legacy.user_id)

        owned = self.crud_alerts.create_alert(
            db=self.db,
            user_id=self.user_a.id,
            alert_type=self.models.AlertType.BRUTE_FORCE,
            severity=self.models.AlertSeverity.HIGH,
            source_identifier="alice-src",
            description="alice alert",
        )
        self.assertEqual(owned.user_id, self.user_a.id)
        self.assertIn(owned, self.user_a.alerts)

    def test_migration_metadata_upgrade_and_downgrade_operations(self):
        mig = _load_migration_module()
        self.assertEqual(mig.revision, "e7b2a9d14f0c")
        self.assertEqual(mig.down_revision, "c3754929c584")

        mock_op = MagicMock()
        with patch.object(mig, "op", mock_op):
            mig.upgrade()
        mock_op.add_column.assert_called_once()
        mock_op.create_index.assert_called_once()
        mock_op.create_foreign_key.assert_called_once_with(
            mig.FK_ALERTS_USER_ID_USERS, "alerts", "users", ["user_id"], ["id"]
        )
        mock_op.execute.assert_called_once()

        mock_op.reset_mock()
        with patch.object(mig, "op", mock_op):
            mig.downgrade()
        mock_op.drop_constraint.assert_called_once_with(
            mig.FK_ALERTS_USER_ID_USERS, "alerts", type_="foreignkey"
        )
        mock_op.drop_index.assert_called_once()
        mock_op.drop_column.assert_called_once_with("alerts", "user_id")
        mock_op.execute.assert_not_called()

    def test_migration_backfill_sql_unambiguous_only_and_preserves_rows(self):
        mig = _load_migration_module()
        conn = sqlite3.connect(":memory:")
        try:
            conn.executescript(
                """
                CREATE TABLE users (id INTEGER PRIMARY KEY);
                CREATE TABLE events (id INTEGER PRIMARY KEY, source TEXT NOT NULL, user_id INTEGER NOT NULL);
                CREATE TABLE alerts (
                    id INTEGER PRIMARY KEY,
                    source_identifier TEXT,
                    description TEXT NOT NULL,
                    user_id INTEGER
                );
                INSERT INTO users (id) VALUES (1), (2);
                -- unambiguous source owned only by user 1
                INSERT INTO events (id, source, user_id) VALUES (1, 'solo-src', 1), (2, 'solo-src', 1);
                -- ambiguous source shared by user 1 and user 2
                INSERT INTO events (id, source, user_id) VALUES (3, 'shared-src', 1), (4, 'shared-src', 2);

                INSERT INTO alerts (id, source_identifier, description, user_id) VALUES
                    (10, 'solo-src', 'should backfill', NULL),
                    (20, 'shared-src', 'ambiguous stays null', NULL),
                    (30, 'orphan-src', 'no events stays null', NULL),
                    (40, NULL, 'null source stays null', NULL),
                    (50, 'solo-src', 'already assigned', 2);
                """
            )
            conn.execute(mig.BACKFILL_ALERTS_USER_ID_SQL)
            rows = conn.execute(
                "SELECT id, description, user_id FROM alerts ORDER BY id"
            ).fetchall()
            self.assertEqual(
                rows,
                [
                    (10, "should backfill", 1),
                    (20, "ambiguous stays null", None),
                    (30, "no events stays null", None),
                    (40, "null source stays null", None),
                    (50, "already assigned", 2),
                ],
            )
        finally:
            conn.close()

    # --- Detection rules ---

    def test_brute_force_isolated_by_user_and_dedup_returns_none(self):
        # User A adds 9 failed logins; User B adds 1 with identical source.
        self._add_events(self.user_a.id, "shared-gw", "failed_login", 9)
        bob_event = self._add_events(self.user_b.id, "shared-gw", "failed_login", 1)
        self.assertIsNone(self.rules.check_brute_force(self.db, bob_event))

        # User A hits 10 -> alert created for User A.
        alice_10th = self._add_events(self.user_a.id, "shared-gw", "failed_login", 1)
        alice_alert = self.rules.check_brute_force(self.db, alice_10th)
        self.assertIsNotNone(alice_alert)
        self.assertEqual(alice_alert.user_id, self.user_a.id)
        self.assertEqual(alice_alert.alert_type, self.models.AlertType.BRUTE_FORCE)

        # Deduplicated re-evaluation for User A returns None.
        self.assertIsNone(self.rules.check_brute_force(self.db, alice_10th))

        # User B adds 9 more (total 10 for User B) -> User A's open alert does NOT suppress User B.
        bob_10th = self._add_events(self.user_b.id, "shared-gw", "failed_login", 9)
        bob_alert = self.rules.check_brute_force(self.db, bob_10th)
        self.assertIsNotNone(bob_alert)
        self.assertEqual(bob_alert.user_id, self.user_b.id)

    def test_existing_duplicate_open_alerts_do_not_create_another(self):
        self._add_events(self.user_a.id, "duplicate-src", "failed_login", 10)
        self.db.add_all(
            [
                self.models.Alert(
                    user_id=self.user_a.id,
                    alert_type=self.models.AlertType.BRUTE_FORCE,
                    severity=self.models.AlertSeverity.HIGH,
                    source_identifier="duplicate-src",
                    description="existing duplicate",
                )
                for _ in range(2)
            ]
        )
        self.db.commit()
        event = (
            self.db.query(self.models.Event)
            .filter_by(user_id=self.user_a.id, source="duplicate-src")
            .first()
        )

        self.assertIsNone(self.rules.check_brute_force(self.db, event))
        self.assertEqual(
            self.db.query(self.models.Alert)
            .filter_by(
                user_id=self.user_a.id,
                alert_type=self.models.AlertType.BRUTE_FORCE,
                source_identifier="duplicate-src",
                resolved=False,
            )
            .count(),
            2,
        )

    def test_suspicious_auth_isolated_by_user(self):
        self._add_events(self.user_a.id, "shared-auth", "failed_login", 50)
        bob_success = self._add_events(self.user_b.id, "shared-auth", "successful_login", 1)
        self.assertIsNone(self.rules.check_suspicious_auth(self.db, bob_success))

        alice_success = self._add_events(self.user_a.id, "shared-auth", "successful_login", 1)
        alice_alert = self.rules.check_suspicious_auth(self.db, alice_success)
        self.assertIsNotNone(alice_alert)
        self.assertEqual(alice_alert.user_id, self.user_a.id)
        self.assertEqual(alice_alert.alert_type, self.models.AlertType.SUSPICIOUS_AUTH)

        # Deduplication prevents returning existing alert again.
        self.assertIsNone(self.rules.check_suspicious_auth(self.db, alice_success))

    def test_api_abuse_isolated_by_user(self):
        self._add_events(self.user_a.id, "shared-api", "req", 99)
        bob_event = self._add_events(self.user_b.id, "shared-api", "req", 1)
        self.assertIsNone(self.rules.check_api_abuse(self.db, bob_event))

        alice_100th = self._add_events(self.user_a.id, "shared-api", "req", 1)
        alice_alert = self.rules.check_api_abuse(self.db, alice_100th)
        self.assertIsNotNone(alice_alert)
        self.assertEqual(alice_alert.user_id, self.user_a.id)
        self.assertEqual(alice_alert.alert_type, self.models.AlertType.API_ABUSE)

        self.assertIsNone(self.rules.check_api_abuse(self.db, alice_100th))

    def test_run_all_rules_returns_only_newly_created_alerts(self):
        created_bf = self.models.Alert(id=1, user_id=self.user_a.id)
        created_api = self.models.Alert(id=2, user_id=self.user_a.id)
        event = types.SimpleNamespace(user_id=self.user_a.id)

        with patch.object(
            self.rules, "check_brute_force", return_value=created_bf
        ), patch.object(
            self.rules, "check_suspicious_auth", return_value=None
        ), patch.object(
            self.rules, "check_api_abuse", return_value=created_api
        ):
            result = self.rules.run_all_rules(self.db, event)

        self.assertEqual(result, [created_bf, created_api])

    # --- CRUD & API authorization ---

    def test_crud_requires_user_id_and_blocks_cross_user_resolve(self):
        with self.assertRaises(TypeError):
            self.crud_alerts.get_alerts(self.db)
        with self.assertRaises(TypeError):
            self.crud_alerts.get_alert_stats(self.db)
        with self.assertRaises(TypeError):
            self.crud_alerts.get_alert_by_id(self.db, 1)
        with self.assertRaises(ValueError):
            self.crud_alerts.get_alerts(self.db, user_id=True)

        bob_alert = self.crud_alerts.create_alert(
            self.db,
            user_id=self.user_b.id,
            alert_type=self.models.AlertType.BRUTE_FORCE,
            severity=self.models.AlertSeverity.HIGH,
            source_identifier="bob-src",
            description="bob",
        )
        null_alert = self.models.Alert(
            user_id=None,
            alert_type=self.models.AlertType.API_ABUSE,
            severity=self.models.AlertSeverity.CRITICAL,
            source_identifier="null-src",
            description="legacy",
        )
        self.db.add(null_alert)
        self.db.commit()

        with self.assertRaises(ValueError):
            self.crud_alerts.resolve_alert(self.db, bob_alert, user_id=self.user_a.id)
        with self.assertRaises(ValueError):
            self.crud_alerts.resolve_alert(self.db, null_alert, user_id=self.user_a.id)

    def test_alert_api_scoping_stats_and_resolve(self):
        alice_high = self.crud_alerts.create_alert(
            self.db,
            user_id=self.user_a.id,
            alert_type=self.models.AlertType.BRUTE_FORCE,
            severity=self.models.AlertSeverity.HIGH,
            source_identifier="a1",
            description="alice high",
        )
        alice_crit = self.crud_alerts.create_alert(
            self.db,
            user_id=self.user_a.id,
            alert_type=self.models.AlertType.SUSPICIOUS_AUTH,
            severity=self.models.AlertSeverity.CRITICAL,
            source_identifier="a2",
            description="alice crit",
        )
        bob_alert = self.crud_alerts.create_alert(
            self.db,
            user_id=self.user_b.id,
            alert_type=self.models.AlertType.API_ABUSE,
            severity=self.models.AlertSeverity.HIGH,
            source_identifier="b1",
            description="bob high",
        )
        null_alert = self.models.Alert(
            user_id=None,
            alert_type=self.models.AlertType.API_ABUSE,
            severity=self.models.AlertSeverity.CRITICAL,
            source_identifier="orphan",
            description="legacy orphan",
        )
        self.db.add(null_alert)
        self.db.commit()
        self.db.refresh(null_alert)

        app = FastAPI()
        app.include_router(self.router_alerts.router)
        app.dependency_overrides[self.deps.get_db] = lambda: self.db

        # Unauthenticated check
        unauth_client = TestClient(app)
        self.assertEqual(unauth_client.get("/alerts").status_code, 401)

        # Authenticate as User A
        app.dependency_overrides[self.deps.get_current_user] = lambda: self.user_a
        client = TestClient(app)

        # List ignores client user_id param and hides User B + NULL alerts
        resp = client.get("/alerts", params={"user_id": self.user_b.id})
        self.assertEqual(resp.status_code, 200)
        listed_ids = {item["id"] for item in resp.json()}
        self.assertEqual(listed_ids, {alice_high.id, alice_crit.id})
        page_one = client.get("/alerts", params={"skip": 0, "limit": 1})
        page_two = client.get("/alerts", params={"skip": 1, "limit": 1})
        self.assertEqual(page_one.status_code, 200)
        self.assertEqual(page_two.status_code, 200)
        self.assertEqual(len(page_one.json()), 1)
        self.assertEqual(len(page_two.json()), 1)
        self.assertNotEqual(page_one.json()[0]["id"], page_two.json()[0]["id"])
        self.assertEqual(
            client.get("/alerts", params={"skip": -1}).status_code, 422
        )
        self.assertEqual(
            client.get("/alerts", params={"limit": 101}).status_code, 422
        )

        # Stats are scoped strictly to User A
        stats = client.get("/alerts/stats", params={"user_id": self.user_b.id}).json()
        self.assertEqual(
            stats,
            {
                "total_alerts": 2,
                "resolved_alerts": 0,
                "unresolved_alerts": 2,
                "high_severity_alerts": 1,
                "critical_severity_alerts": 1,
            },
        )

        # Cannot get or resolve User B's alert, NULL alert, or non-existent alert
        for blocked_id in (bob_alert.id, null_alert.id, 999999):
            with self.subTest(alert_id=blocked_id):
                self.assertEqual(client.get(f"/alerts/{blocked_id}").status_code, 404)
                self.assertEqual(
                    client.patch(f"/alerts/{blocked_id}/resolve").status_code, 404
                )

        # User B's alert remains unresolved
        self.db.refresh(bob_alert)
        self.assertFalse(bob_alert.resolved)

        # User A can retrieve and resolve own alert
        self.assertEqual(client.get(f"/alerts/{alice_high.id}").status_code, 200)
        res = client.patch(f"/alerts/{alice_high.id}/resolve")
        self.assertEqual(res.status_code, 200)
        self.assertTrue(res.json()["resolved"])

        # Stats reflect resolution for User A
        updated_stats = client.get("/alerts/stats").json()
        self.assertEqual(updated_stats["resolved_alerts"], 1)
        self.assertEqual(updated_stats["unresolved_alerts"], 1)

    # --- Celery process_event ---

    def test_process_event_commits_returned_alerts_and_effects_once(self):
        event = self._add_events(self.user_a.id, "worker-src", "failed_login", 1)
        alert_1 = self.crud_alerts.create_alert(
            self.db,
            user_id=self.user_a.id,
            alert_type=self.models.AlertType.BRUTE_FORCE,
            severity=self.models.AlertSeverity.HIGH,
            source_identifier="worker-src",
            description="first",
        )
        alert_2 = self.crud_alerts.create_alert(
            self.db,
            user_id=self.user_a.id,
            alert_type=self.models.AlertType.API_ABUSE,
            severity=self.models.AlertSeverity.HIGH,
            source_identifier="worker-src",
            description="second",
        )
        self.db.commit()

        with patch.object(
            self.tasks, "SessionLocal", self.Session
        ), patch.object(
            self.tasks, "run_all_rules", return_value=[alert_1, alert_2]
        ) as mock_rules:
            self.assertTrue(self.tasks.process_event(event.id, 1000.0))
            self.assertFalse(self.tasks.process_event(event.id, 1000.0))

        self.db.refresh(event)
        self.assertEqual(event.processing_status, "PROCESSED")
        mock_rules.assert_called_once()
        self.assertEqual(
            self.db.query(self.models.Alert).filter(
                self.models.Alert.user_id == self.user_a.id
            ).count(),
            2,
        )
        outbox_kinds = {
            row.kind
            for row in self.db.query(self.models.OutboxMessage)
            .filter(self.models.OutboxMessage.event_id == event.id)
            .all()
        }
        self.assertEqual(
            outbox_kinds,
            {"INDEX_EVENT", "PUBLISH_ALERT"},
        )


if __name__ == "__main__":
    unittest.main()
