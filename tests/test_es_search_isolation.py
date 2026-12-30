import importlib
import os
import sys
import types
import unittest
from unittest.mock import MagicMock
from unittest.mock import patch

from fastapi import FastAPI
from fastapi.testclient import TestClient

TEST_SECRET = "K9x!mP2vQ7rT4wZ8bN1cF6hJ3kL5nR0s"
TEST_DATABASE_URL = "postgresql://testuser:testpass@db:5432/testdb"
TEST_REDIS_URL = "redis://redis:6379/0"
TEST_ES_URL = "http://elasticsearch:9200"


def _load_es_client():
    mock_es = MagicMock()
    env = {"ELASTICSEARCH_URL": TEST_ES_URL}
    sys.modules.pop("app.es_client", None)
    with patch("dotenv.load_dotenv", return_value=False), patch.dict(
        os.environ, env, clear=True
    ), patch("elasticsearch.Elasticsearch", return_value=mock_es):
        mod = importlib.import_module("app.es_client")
    return mod, mock_es


def _load_events_router(es_client_module):
    env = {
        "JWT_SECRET_KEY": TEST_SECRET,
        "JWT_ALGORITHM": "HS256",
        "ACCESS_TOKEN_EXPIRE_MINUTES": "15",
        "DATABASE_URL": TEST_DATABASE_URL,
        "REDIS_URL": TEST_REDIS_URL,
        "ELASTICSEARCH_URL": TEST_ES_URL,
    }
    sys.modules["app.es_client"] = es_client_module
    for name in (
        "app.routers.events",
        "app.dependencies",
        "app.auth_utils",
        "app.database",
        "app.redis_client",
        "app.tasks",
        "app.celery_app",
    ):
        sys.modules.pop(name, None)

    with patch("dotenv.load_dotenv", return_value=False), patch.dict(
        os.environ, env, clear=True
    ):
        events_mod = importlib.import_module("app.routers.events")
        deps_mod = importlib.import_module("app.dependencies")
    return events_mod, deps_mod


class TestElasticsearchSearchIsolation(unittest.TestCase):
    def setUp(self):
        self.es_mod, self.mock_es = _load_es_client()
        self.sample_hits = [
            {
                "_source": {
                    "source": "auth-svc",
                    "severity": "HIGH",
                    "message": "failed_login",
                    "timestamp": "2026-12-29T12:00:00+00:00",
                    "user_id": 7,
                }
            }
        ]
        self.mock_es.search.return_value = {"hits": {"hits": self.sample_hits}}

    def test_search_events_requires_user_id(self):
        with self.assertRaises(TypeError):
            self.es_mod.search_events()

        for bad_user_id in (None, True, False, "7"):
            with self.subTest(user_id=bad_user_id):
                with self.assertRaises(ValueError):
                    self.es_mod.search_events(user_id=bad_user_id)

    def test_filter_present_without_optional_params(self):
        results = self.es_mod.search_events(user_id=7)

        self.assertEqual(results, [self.sample_hits[0]["_source"]])
        self.mock_es.search.assert_called_once()
        kwargs = self.mock_es.search.call_args.kwargs
        self.assertEqual(kwargs["index"], self.es_mod.INDEX_NAME)
        self.assertEqual(kwargs["size"], 50)
        self.assertNotIn("match_all", kwargs["body"]["query"])
        self.assertEqual(
            kwargs["body"],
            {
                "query": {
                    "bool": {
                        "filter": [{"term": {"user_id": 7}}],
                    }
                }
            },
        )

    def test_filter_present_with_query_only(self):
        self.es_mod.search_events(user_id=7, query="failed_login", limit=10)

        kwargs = self.mock_es.search.call_args.kwargs
        self.assertEqual(kwargs["size"], 10)
        self.assertEqual(
            kwargs["body"],
            {
                "query": {
                    "bool": {
                        "filter": [{"term": {"user_id": 7}}],
                        "must": [{"match": {"message": "failed_login"}}],
                    }
                }
            },
        )

    def test_filter_present_with_severity_only(self):
        self.es_mod.search_events(user_id=7, severity="HIGH")

        kwargs = self.mock_es.search.call_args.kwargs
        self.assertEqual(
            kwargs["body"],
            {
                "query": {
                    "bool": {
                        "filter": [{"term": {"user_id": 7}}],
                        "must": [{"term": {"severity": "HIGH"}}],
                    }
                }
            },
        )

    def test_filter_present_with_query_and_severity(self):
        self.es_mod.search_events(
            user_id=7, query="failed_login", severity="HIGH", limit=25
        )

        kwargs = self.mock_es.search.call_args.kwargs
        self.assertEqual(kwargs["size"], 25)
        self.assertEqual(
            kwargs["body"],
            {
                "query": {
                    "bool": {
                        "filter": [{"term": {"user_id": 7}}],
                        "must": [
                            {"match": {"message": "failed_login"}},
                            {"term": {"severity": "HIGH"}},
                        ],
                    }
                }
            },
        )

    def test_api_passes_authenticated_user_id_and_ignores_client_user_id(self):
        events_mod, deps_mod = _load_events_router(self.es_mod)
        app = FastAPI()
        app.include_router(events_mod.router)
        fake_user = types.SimpleNamespace(id=42, username="alice")
        app.dependency_overrides[deps_mod.get_current_user] = lambda: fake_user

        client = TestClient(app)
        resp = client.get(
            "/events/search",
            params={"q": "failed_login", "severity": "HIGH", "limit": 15, "user_id": 999},
        )

        self.assertEqual(resp.status_code, 200)
        self.assertEqual(
            resp.json(),
            {"count": 1, "results": [self.sample_hits[0]["_source"]]},
        )
        kwargs = self.mock_es.search.call_args.kwargs
        self.assertEqual(kwargs["size"], 15)
        self.assertEqual(
            kwargs["body"]["query"]["bool"]["filter"],
            [{"term": {"user_id": 42}}],
        )
        self.assertEqual(
            kwargs["body"]["query"]["bool"]["must"],
            [
                {"match": {"message": "failed_login"}},
                {"term": {"severity": "HIGH"}},
            ],
        )

    def test_api_unauthenticated_returns_401(self):
        events_mod, _ = _load_events_router(self.es_mod)
        app = FastAPI()
        app.include_router(events_mod.router)

        client = TestClient(app)
        resp = client.get("/events/search")

        self.assertEqual(resp.status_code, 401)
        self.assertEqual(resp.headers.get("www-authenticate"), "Bearer")
        self.mock_es.search.assert_not_called()


if __name__ == "__main__":
    unittest.main()
