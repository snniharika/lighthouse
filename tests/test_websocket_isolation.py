import asyncio
from datetime import datetime
from datetime import timezone
import importlib
import hashlib
import json
import os
import sys
import types
import unittest
from unittest.mock import AsyncMock
from unittest.mock import MagicMock
from unittest.mock import patch

from fastapi import WebSocketDisconnect
from jose import jwt
from starlette.requests import Request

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
        "app.constants",
        "app.auth_utils",
        "app.database",
        "app.models.models",
        "app.crud.user",
        "app.crud.alerts",
        "app.redis_client",
        "app.es_client",
        "app.tasks",
        "app.routers.events",
        "app.routers.auth",
        "app.routers.websocket",
        "app.dependencies",
        "app.celery_app",
    ):
        sys.modules.pop(name, None)

    mock_es = MagicMock()
    with patch("dotenv.load_dotenv", return_value=False), patch.dict(
        os.environ, env, clear=True
    ), patch("elasticsearch.Elasticsearch", return_value=mock_es):
        constants = importlib.import_module("app.constants")
        auth = importlib.import_module("app.auth_utils")
        models = importlib.import_module("app.models.models")
        ws = importlib.import_module("app.routers.websocket")
        events = importlib.import_module("app.routers.events")
        auth_router = importlib.import_module("app.routers.auth")
        tasks = importlib.import_module("app.tasks")
    return constants, auth, models, ws, events, auth_router, tasks


class _FakeWebSocket:
    def __init__(self, headers=None, query_params=None, disconnect_on_receive=False):
        self.headers = {k.lower(): v for k, v in (headers or {}).items()}
        self.query_params = query_params or {}
        self.disconnect_on_receive = disconnect_on_receive
        self.accepted = False
        self.closed = False
        self.close_code = None
        self.sent_texts = []

    async def accept(self):
        self.accepted = True

    async def close(self, code=1000):
        self.closed = True
        self.close_code = code

    async def send_text(self, data: str):
        self.sent_texts.append(data)

    async def receive(self):
        if self.disconnect_on_receive:
            raise WebSocketDisconnect()
        await asyncio.Future()


class _FakePubSub:
    def __init__(
        self,
        messages=None,
        subscribe_error=None,
        listen_error=None,
        block_listen=False,
    ):
        self.messages = list(messages or [])
        self.subscribe_error = subscribe_error
        self.listen_error = listen_error
        self.block_listen = block_listen
        self.subscribed_channels = []
        self.unsubscribed_channels = []
        self.closed = False

    async def subscribe(self, channel: str):
        if self.subscribe_error is not None:
            raise self.subscribe_error
        self.subscribed_channels.append(channel)

    async def unsubscribe(self, channel: str):
        self.unsubscribed_channels.append(channel)

    async def aclose(self):
        self.closed = True

    async def listen(self):
        for msg in self.messages:
            yield msg
        if self.listen_error is not None:
            raise self.listen_error
        if self.block_listen:
            await asyncio.Future()


class _FakeRedis:
    def __init__(self, pubsub: _FakePubSub | None = None):
        self._pubsub = pubsub or _FakePubSub()
        self.published = []
        self.closed = False
        self.values = {}

    def pubsub(self):
        return self._pubsub

    async def set(self, key, value, ex=None, nx=False):
        if nx and key in self.values:
            return None
        self.values[key] = value
        self.ttl = ex
        return True

    async def getdel(self, key):
        return self.values.pop(key, None)

    async def publish(self, channel: str, message: str):
        self.published.append((channel, message))

    async def aclose(self):
        self.closed = True


class TestWebSocketAuthAndTenantIsolation(unittest.TestCase):
    def setUp(self):
        (
            self.constants,
            self.auth,
            self.models,
            self.ws,
            self.events,
            self.auth_router,
            self.tasks,
        ) = _load_modules()
        self.user_a = types.SimpleNamespace(id=1, username="alice")
        self.user_b = types.SimpleNamespace(id=2, username="bob")
        self.ws.manager.active_connections.clear()

    def _expired_token(self, username: str = "alice") -> str:
        now = int(datetime.now(timezone.utc).timestamp())
        return jwt.encode(
            {
                "sub": username,
                "iat": now - 600,
                "nbf": now - 600,
                "exp": now - 60,
                "jti": "11111111-1111-4111-8111-111111111111",
                "type": "access",
            },
            TEST_SECRET,
            algorithm="HS256",
        )

    def _run_ws_rejection(self, endpoint_fn, ws_obj, user_lookup_result=None):
        fake_db = MagicMock()
        fake_redis = _FakeRedis()
        with patch.object(
            self.ws, "SessionLocal", return_value=fake_db
        ), patch.object(
            self.ws, "get_user_by_username", return_value=user_lookup_result
        ), patch.object(
            self.ws, "get_redis", return_value=fake_redis
        ) as mock_get_redis:
            asyncio.run(endpoint_fn(ws_obj))

        self.assertFalse(ws_obj.accepted)
        self.assertTrue(ws_obj.closed)
        self.assertEqual(ws_obj.close_code, 1008)
        mock_get_redis.assert_not_called()
        self.assertEqual(fake_redis._pubsub.subscribed_channels, [])
        self.assertEqual(self.ws.manager.active_connections, [])
        return fake_db

    # --- Channel helpers ---

    def test_channel_helpers_and_no_global_channel_constants(self):
        self.assertEqual(self.constants.user_event_channel(1), "events:user:1")
        self.assertEqual(self.constants.user_alert_channel(2), "alerts:user:2")
        self.assertEqual(
            self.constants.user_alert_summary_channel(3), "alert_summary:user:3"
        )
        self.assertFalse(hasattr(self.constants, "EVENT_CHANNEL"))
        self.assertFalse(hasattr(self.constants, "ALERT_CHANNEL"))
        self.assertFalse(hasattr(self.constants, "ALERT_SUMMARY_CHANNEL"))

        for bad_id in (0, -1, True, False, "1", None):
            with self.subTest(user_id=bad_id):
                with self.assertRaises(ValueError):
                    self.constants.user_event_channel(bad_id)

    # --- Authentication rejections (both endpoints) ---

    def test_missing_token_rejected_and_query_param_ignored(self):
        for fn in (self.ws.websocket_stream, self.ws.websocket_alerts):
            with self.subTest(endpoint=fn.__name__):
                valid_token = self.auth.create_access_token({"sub": "alice"})
                ws_obj = _FakeWebSocket(query_params={"token": valid_token})
                self._run_ws_rejection(fn, ws_obj, user_lookup_result=self.user_a)

    def test_invalid_token_rejected(self):
        for fn in (self.ws.websocket_stream, self.ws.websocket_alerts):
            with self.subTest(endpoint=fn.__name__):
                ws_obj = _FakeWebSocket(
                    headers={"Authorization": "Bearer not-a-valid-token"}
                )
                self._run_ws_rejection(fn, ws_obj, user_lookup_result=self.user_a)

                ws_basic = _FakeWebSocket(headers={"Authorization": "Basic abc123"})
                self._run_ws_rejection(fn, ws_basic, user_lookup_result=self.user_a)

    def test_expired_token_rejected(self):
        expired = self._expired_token("alice")
        for fn in (self.ws.websocket_stream, self.ws.websocket_alerts):
            with self.subTest(endpoint=fn.__name__):
                ws_obj = _FakeWebSocket(headers={"Authorization": f"Bearer {expired}"})
                self._run_ws_rejection(fn, ws_obj, user_lookup_result=self.user_a)

    def test_valid_token_for_deleted_user_rejected_and_db_closed(self):
        valid = self.auth.create_access_token({"sub": "deleted_user"})
        for fn in (self.ws.websocket_stream, self.ws.websocket_alerts):
            with self.subTest(endpoint=fn.__name__):
                ws_obj = _FakeWebSocket(headers={"Authorization": f"Bearer {valid}"})
                fake_db = self._run_ws_rejection(fn, ws_obj, user_lookup_result=None)
                fake_db.close.assert_called_once()

    def test_websocket_ticket_requires_auth_and_expires_after_one_use(self):
        from fastapi import FastAPI
        from fastapi.testclient import TestClient

        app = FastAPI()
        app.include_router(self.auth_router.router)
        client = TestClient(app)
        self.assertEqual(client.post("/auth/ws-ticket").status_code, 401)

        app.dependency_overrides[self.auth_router.get_current_user] = (
            lambda: self.user_a
        )
        ticket_store = _FakeRedis()
        with patch.object(self.auth_router, "get_redis", return_value=ticket_store):
            response = client.post("/auth/ws-ticket")

        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.headers["cache-control"], "no-store")
        self.assertEqual(response.json()["expires_in"], 30)
        self.assertEqual(ticket_store.ttl, 30)
        self.assertEqual(len(response.json()["ticket"]), 43)
        self.assertEqual(len(ticket_store.values), 1)
        self.assertNotIn(response.json()["ticket"], ticket_store.values)
        self.assertTrue(all(len(key) == 81 for key in ticket_store.values))

    def test_websocket_ticket_is_single_use_and_subscribes_only_to_owner(self):
        ticket = "single-use-ticket"
        key = "websocket-ticket:" + hashlib.sha256(
            ticket.encode("utf-8")
        ).hexdigest()
        fake_redis = _FakeRedis(
            _FakePubSub(
                messages=[
                    {"type": "message", "data": '{"id": 4, "user_id": 1}'}
                ],
                listen_error=WebSocketDisconnect(),
            )
        )
        fake_redis.values[key] = self.user_a.username

        first_socket = _FakeWebSocket(query_params={"ticket": ticket})
        with patch.object(
            self.ws, "SessionLocal", return_value=MagicMock()
        ), patch.object(
            self.ws, "get_user_by_username", return_value=self.user_a
        ), patch.object(
            self.ws, "get_redis", return_value=fake_redis
        ):
            asyncio.run(self.ws.websocket_stream(first_socket))

        self.assertTrue(first_socket.accepted)
        self.assertEqual(first_socket.sent_texts, ['{"id": 4, "user_id": 1}'])
        self.assertEqual(fake_redis._pubsub.subscribed_channels, ["events:user:1"])
        self.assertNotIn(key, fake_redis.values)

        second_socket = _FakeWebSocket(query_params={"ticket": ticket})
        with patch.object(
            self.ws, "get_redis", return_value=fake_redis
        ):
            asyncio.run(self.ws.websocket_stream(second_socket))
        self.assertFalse(second_socket.accepted)
        self.assertEqual(second_socket.close_code, 1008)
        self.assertEqual(fake_redis._pubsub.subscribed_channels, ["events:user:1"])

    def test_expired_websocket_ticket_is_rejected(self):
        socket = _FakeWebSocket(query_params={"ticket": "expired-ticket"})
        fake_redis = _FakeRedis()
        with patch.object(self.ws, "get_redis", return_value=fake_redis):
            asyncio.run(self.ws.websocket_alerts(socket))
        self.assertFalse(socket.accepted)
        self.assertEqual(socket.close_code, 1008)
        self.assertEqual(fake_redis._pubsub.subscribed_channels, [])

    # --- Per-user subscriptions & cross-user isolation ---

    def test_user_a_subscribes_only_to_user_a_event_and_alert_channels(self):
        token_a = self.auth.create_access_token({"sub": "alice"})

        cases = [
            (self.ws.websocket_stream, "events:user:1", '{"user_id": 1}'),
            (self.ws.websocket_alerts, "alerts:user:1", '{"id": 10}'),
        ]
        for fn, expected_channel, payload in cases:
            with self.subTest(endpoint=fn.__name__):
                ws_obj = _FakeWebSocket(headers={"Authorization": f"Bearer {token_a}"})
                fake_db = MagicMock()
                fake_pubsub = _FakePubSub(
                    messages=[
                        {"type": "subscribe", "data": 1},
                        {"type": "message", "data": payload},
                    ],
                    listen_error=WebSocketDisconnect(),
                )
                fake_redis = _FakeRedis(fake_pubsub)

                with patch.object(
                    self.ws, "SessionLocal", return_value=fake_db
                ), patch.object(
                    self.ws, "get_user_by_username", return_value=self.user_a
                ), patch.object(
                    self.ws, "get_redis", return_value=fake_redis
                ):
                    asyncio.run(fn(ws_obj))

                # DB session closed before streaming
                fake_db.close.assert_called_once()
                self.assertTrue(ws_obj.accepted)
                self.assertEqual(fake_pubsub.subscribed_channels, [expected_channel])
                self.assertEqual(ws_obj.sent_texts, [payload])
                self.assertEqual(fake_pubsub.unsubscribed_channels, [expected_channel])
                self.assertTrue(fake_pubsub.closed)
                self.assertTrue(fake_redis.closed)
                self.assertEqual(self.ws.manager.active_connections, [])

    def test_user_a_cannot_receive_user_b_published_events_or_alerts(self):
        # Simulated in-memory Redis pubsub broker keyed strictly by channel name.
        channels: dict[str, list[str]] = {}

        class _BrokerRedis:
            async def publish(self, channel: str, msg: str):
                channels.setdefault(channel, []).append(msg)

            async def aclose(self):
                pass

        broker = _BrokerRedis()
        fake_event = types.SimpleNamespace(
            id=1,
            source="auth",
            severity="HIGH",
            message="failed_login",
            timestamp=datetime(2026, 12, 29, 12, 0, tzinfo=timezone.utc),
            user_id=self.user_b.id,
        )
        fake_alert_b = types.SimpleNamespace(
            id=99,
            user_id=self.user_b.id,
            alert_type=self.models.AlertType.BRUTE_FORCE,
            severity=self.models.AlertSeverity.HIGH,
            source_identifier="auth",
            description="bob alert",
            created_at=datetime(2026, 12, 29, 12, 0, tzinfo=timezone.utc),
            resolved=False,
        )

        # User B event and alert published
        with patch.object(self.tasks, "get_redis", return_value=broker):
            asyncio.run(self.tasks.publish_alert(fake_alert_b))
        asyncio.run(
            broker.publish(
                self.constants.user_event_channel(fake_event.user_id),
                json.dumps({"id": fake_event.id, "user_id": fake_event.user_id}),
            )
        )

        # Only User B channels hold User B's messages
        self.assertEqual(channels.get("events:user:1", []), [])
        self.assertEqual(channels.get("alerts:user:1", []), [])
        self.assertEqual(len(channels.get("events:user:2", [])), 1)
        self.assertEqual(len(channels.get("alerts:user:2", [])), 1)

    # --- Publishing ---

    def test_ingest_event_leaves_durable_dispatch_to_outbox(self):
        fake_event = types.SimpleNamespace(
            id=5,
            source="api",
            severity="HIGH",
            message="failed_login",
            timestamp=datetime(2026, 12, 29, 12, 0, tzinfo=timezone.utc),
            user_id=self.user_a.id,
        )
        event_data = types.SimpleNamespace(
            source="api", severity="HIGH", message="failed_login"
        )
        fake_request = Request(
            {
                "type": "http",
                "method": "POST",
                "path": "/events/ingest",
                "headers": [],
                "client": ("127.0.0.1", 12345),
            }
        )
        with patch.object(
            self.events, "create_event", return_value=fake_event
        ):
            result = asyncio.run(
                self.events.ingest_event(
                    request=fake_request,
                    event_data=event_data,
                    db=MagicMock(),
                    current_user=self.user_a,
                )
            )

        self.assertIs(result, fake_event)

    def test_publish_alert_uses_owner_channel_and_skips_null_user_id(self):
        fake_redis = _FakeRedis()
        alert_owned = types.SimpleNamespace(
            id=7,
            user_id=42,
            alert_type=self.models.AlertType.API_ABUSE,
            severity=self.models.AlertSeverity.HIGH,
            source_identifier="gw",
            description="abuse",
            created_at=datetime(2026, 12, 29, 12, 0, tzinfo=timezone.utc),
            resolved=False,
        )
        alert_null = types.SimpleNamespace(
            id=8,
            user_id=None,
            alert_type=self.models.AlertType.API_ABUSE,
            severity=self.models.AlertSeverity.HIGH,
            source_identifier="gw",
            description="legacy",
            created_at=datetime(2026, 12, 29, 12, 0, tzinfo=timezone.utc),
            resolved=False,
        )
        with patch.object(self.tasks, "get_redis", return_value=fake_redis):
            asyncio.run(self.tasks.publish_alert(alert_owned))
            asyncio.run(self.tasks.publish_alert(alert_null))

        self.assertEqual(len(fake_redis.published), 1)
        self.assertEqual(fake_redis.published[0][0], "alerts:user:42")
        self.assertTrue(fake_redis.closed)

    def test_generate_alert_summary_groups_and_publishes_per_user(self):
        now = datetime.now(timezone.utc)
        alerts = [
            types.SimpleNamespace(
                user_id=1, severity=self.models.AlertSeverity.HIGH, created_at=now
            ),
            types.SimpleNamespace(
                user_id=1, severity=self.models.AlertSeverity.CRITICAL, created_at=now
            ),
            types.SimpleNamespace(
                user_id=2, severity=self.models.AlertSeverity.HIGH, created_at=now
            ),
        ]
        fake_db = MagicMock()
        fake_db.query.return_value.filter.return_value.all.return_value = alerts
        fake_redis = _FakeRedis()

        with patch.object(
            self.tasks, "SessionLocal", return_value=fake_db
        ), patch.object(self.tasks, "get_redis", return_value=fake_redis):
            summaries = self.tasks.generate_alert_summary()

        fake_db.close.assert_called_once()
        self.assertEqual(set(summaries.keys()), {1, 2})
        self.assertEqual(summaries[1]["total_alerts"], 2)
        self.assertEqual(summaries[1]["high"], 1)
        self.assertEqual(summaries[1]["critical"], 1)
        self.assertEqual(summaries[2]["total_alerts"], 1)
        self.assertEqual(
            [ch for ch, _ in fake_redis.published],
            ["alert_summary:user:1", "alert_summary:user:2"],
        )

    # --- Resource cleanup on subscription & stream errors ---

    def test_cleanup_on_subscribe_failure(self):
        token_a = self.auth.create_access_token({"sub": "alice"})
        ws_obj = _FakeWebSocket(headers={"Authorization": f"Bearer {token_a}"})
        fake_db = MagicMock()
        fake_pubsub = _FakePubSub(subscribe_error=RuntimeError("redis down"))
        fake_redis = _FakeRedis(fake_pubsub)

        with patch.object(
            self.ws, "SessionLocal", return_value=fake_db
        ), patch.object(
            self.ws, "get_user_by_username", return_value=self.user_a
        ), patch.object(
            self.ws, "get_redis", return_value=fake_redis
        ):
            asyncio.run(self.ws.websocket_stream(ws_obj))

        self.assertTrue(ws_obj.accepted)
        self.assertTrue(ws_obj.closed)
        self.assertEqual(ws_obj.close_code, 1011)
        self.assertEqual(fake_pubsub.unsubscribed_channels, [])
        self.assertTrue(fake_pubsub.closed)
        self.assertTrue(fake_redis.closed)
        self.assertEqual(self.ws.manager.active_connections, [])

    def test_cleanup_on_listen_exception(self):
        token_a = self.auth.create_access_token({"sub": "alice"})
        ws_obj = _FakeWebSocket(headers={"Authorization": f"Bearer {token_a}"})
        fake_db = MagicMock()
        fake_pubsub = _FakePubSub(listen_error=RuntimeError("stream broken"))
        fake_redis = _FakeRedis(fake_pubsub)

        with patch.object(
            self.ws, "SessionLocal", return_value=fake_db
        ), patch.object(
            self.ws, "get_user_by_username", return_value=self.user_a
        ), patch.object(
            self.ws, "get_redis", return_value=fake_redis
        ):
            asyncio.run(self.ws.websocket_alerts(ws_obj))

        self.assertTrue(ws_obj.closed)
        self.assertEqual(ws_obj.close_code, 1011)
        self.assertEqual(fake_pubsub.unsubscribed_channels, ["alerts:user:1"])
        self.assertTrue(fake_pubsub.closed)
        self.assertTrue(fake_redis.closed)
        self.assertEqual(self.ws.manager.active_connections, [])

    def test_idle_websocket_disconnect_cleans_up_redis_resources(self):
        token_a = self.auth.create_access_token({"sub": "alice"})
        ws_obj = _FakeWebSocket(
            headers={"Authorization": f"Bearer {token_a}"},
            disconnect_on_receive=True,
        )
        fake_db = MagicMock()
        fake_pubsub = _FakePubSub(block_listen=True)
        fake_redis = _FakeRedis(fake_pubsub)

        with patch.object(
            self.ws, "SessionLocal", return_value=fake_db
        ), patch.object(
            self.ws, "get_user_by_username", return_value=self.user_a
        ), patch.object(
            self.ws, "get_redis", return_value=fake_redis
        ):
            asyncio.run(self.ws.websocket_alerts(ws_obj))

        self.assertTrue(ws_obj.accepted)
        self.assertEqual(fake_pubsub.subscribed_channels, ["alerts:user:1"])
        self.assertEqual(fake_pubsub.unsubscribed_channels, ["alerts:user:1"])
        self.assertTrue(fake_pubsub.closed)
        self.assertTrue(fake_redis.closed)
        self.assertEqual(self.ws.manager.active_connections, [])


if __name__ == "__main__":
    unittest.main()
