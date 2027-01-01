import importlib
import os
import sys
import unittest
from unittest.mock import AsyncMock
from unittest.mock import MagicMock
from unittest.mock import call
from unittest.mock import patch

from elastic_transport import ConnectionError
from fastapi import HTTPException


TEST_DATABASE_URL = "postgresql://testuser:testpass@db:5432/testdb"
TEST_REDIS_URL = "redis://redis:6379/0"
TEST_ES_URL = "http://elasticsearch:9200"
TEST_SECRET = "K9x!mP2vQ7rT4wZ8bN1cF6hJ3kL5nR0s"


def _load_es_client():
    env = {"ELASTICSEARCH_URL": TEST_ES_URL}
    sys.modules.pop("app.es_client", None)
    with patch("dotenv.load_dotenv", return_value=False), patch.dict(
        os.environ, env, clear=True
    ), patch("elasticsearch.Elasticsearch", return_value=MagicMock()):
        return importlib.import_module("app.es_client")


def _load_health(es_module):
    env = {
        "JWT_SECRET_KEY": TEST_SECRET,
        "JWT_ALGORITHM": "HS256",
        "ACCESS_TOKEN_EXPIRE_MINUTES": "15",
        "DATABASE_URL": TEST_DATABASE_URL,
        "REDIS_URL": TEST_REDIS_URL,
        "ELASTICSEARCH_URL": TEST_ES_URL,
    }
    sys.modules["app.es_client"] = es_module
    for name in (
        "app.routers.health",
        "app.dependencies",
        "app.auth_utils",
        "app.database",
        "app.redis_client",
    ):
        sys.modules.pop(name, None)

    with patch("dotenv.load_dotenv", return_value=False), patch.dict(
        os.environ, env, clear=True
    ):
        return importlib.import_module("app.routers.health")


class _FakeClock:
    def __init__(self):
        self.now = 0.0
        self.sleeps = []

    def sleep(self, seconds):
        self.sleeps.append(seconds)
        self.now += seconds


class TestElasticsearchStartup(unittest.TestCase):
    def setUp(self):
        self.es_module = _load_es_client()
        self.client = self.es_module.es_client
        self.client.options.return_value = self.client

    def test_index_initialization_succeeds_immediately(self):
        self.client.indices.exists.return_value = True

        self.es_module.ensure_index()

        self.client.indices.exists.assert_called_once()
        self.client.options.assert_called_once_with(request_timeout=5.0)
        self.client.indices.create.assert_not_called()

    def test_index_creation_uses_options_for_both_request_timeouts(self):
        self.client.indices.exists.return_value = False

        with patch.object(self.es_module.time, "monotonic", return_value=2.0):
            self.es_module._ensure_index_once(deadline=3.0)

        self.assertEqual(
            self.client.options.call_args_list,
            [
                call(request_timeout=1.0),
                call(request_timeout=1.0),
            ],
        )
        self.client.indices.exists.assert_called_once_with(
            index=self.es_module.INDEX_NAME
        )
        self.client.indices.create.assert_called_once_with(
            index=self.es_module.INDEX_NAME,
            mappings={
                "properties": {
                    "source": {"type": "keyword"},
                    "severity": {"type": "keyword"},
                    "message": {"type": "text"},
                    "timestamp": {"type": "date"},
                    "user_id": {"type": "integer"},
                    "metadata": {"type": "object"},
                }
            },
        )

    def test_index_initialization_retries_transient_connection_error(self):
        self.client.indices.exists.side_effect = [
            ConnectionError("name resolution failed"),
            True,
        ]
        clock = _FakeClock()
        with patch.object(self.es_module.time, "monotonic", lambda: clock.now), patch.object(
            self.es_module.time, "sleep", side_effect=clock.sleep
        ):
            self.es_module.ensure_index()

        self.assertEqual(self.client.indices.exists.call_count, 2)
        self.assertEqual(clock.sleeps, [1.0])

    def test_unavailable_elasticsearch_fails_after_bounded_retry_period(self):
        self.client.indices.exists.side_effect = ConnectionError("DNS unavailable")
        clock = _FakeClock()
        self.es_module.STARTUP_RETRY_TIMEOUT_SECONDS = 5.0
        self.es_module.STARTUP_RETRY_BASE_DELAY_SECONDS = 1.0
        self.es_module.STARTUP_RETRY_MAX_DELAY_SECONDS = 2.0

        with patch.object(self.es_module.time, "monotonic", lambda: clock.now), patch.object(
            self.es_module.time, "sleep", side_effect=clock.sleep
        ), self.assertLogs("app.es_client", level="ERROR") as logs:
            with self.assertRaises(ConnectionError):
                self.es_module.ensure_index()

        self.assertEqual(self.client.indices.exists.call_count, 3)
        self.assertEqual(clock.now, 3.0)
        self.assertIn(
            "and 3 attempts",
            "\n".join(logs.output),
        )

    def test_non_transient_initialization_error_is_not_retried(self):
        self.client.indices.exists.side_effect = ValueError("invalid index settings")

        with self.assertLogs("app.es_client", level="ERROR"):
            with self.assertRaisesRegex(ValueError, "invalid index settings"):
                self.es_module.ensure_index()

        self.client.indices.exists.assert_called_once()

    def test_readiness_reports_elasticsearch_unavailable(self):
        health = _load_health(self.es_module)
        self.client.ping.return_value = False
        redis = MagicMock()
        redis.ping = AsyncMock(return_value=True)
        redis.aclose = AsyncMock()

        with patch.object(health, "get_redis", return_value=redis):
            with self.assertRaises(HTTPException) as raised:
                health.readiness(db=MagicMock())

        self.assertEqual(raised.exception.status_code, 503)
        self.assertEqual(
            raised.exception.detail["dependencies"],
            {
                "postgresql": "healthy",
                "redis": "healthy",
                "elasticsearch": "unavailable",
            },
        )

    def test_readiness_reports_all_dependencies_healthy(self):
        health = _load_health(self.es_module)
        self.client.ping.return_value = True
        redis = MagicMock()
        redis.ping = AsyncMock(return_value=True)
        redis.aclose = AsyncMock()

        with patch.object(health, "get_redis", return_value=redis):
            response = health.readiness(db=MagicMock())

        self.assertEqual(response["status"], "ready")
        self.assertEqual(
            response["dependencies"],
            {
                "postgresql": "healthy",
                "redis": "healthy",
                "elasticsearch": "healthy",
            },
        )


if __name__ == "__main__":
    unittest.main()
