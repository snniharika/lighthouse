from dotenv import load_dotenv

from elasticsearch import Elasticsearch
from elastic_transport import ApiError
from elastic_transport import ConnectionError
from elastic_transport import ConnectionTimeout

import os
import logging
import time


load_dotenv()

logger = logging.getLogger(__name__)

STARTUP_RETRY_TIMEOUT_SECONDS = 60.0
STARTUP_RETRY_BASE_DELAY_SECONDS = 1.0
STARTUP_RETRY_MAX_DELAY_SECONDS = 10.0
STARTUP_REQUEST_TIMEOUT_SECONDS = 5.0
_RETRYABLE_STATUS_CODES = frozenset({429, 500, 502, 503, 504})


class _StartupRetryDeadlineExceeded(Exception):
    pass


ES_URL = os.getenv(
    "ELASTICSEARCH_URL"
)

if ES_URL is None:
    raise ValueError(
        "ELASTICSEARCH_URL is not set"
    )


es_client = Elasticsearch(
    ES_URL,
)

INDEX_NAME = "lighthouse-events"


def _is_transient_elasticsearch_error(error: Exception) -> bool:
    if isinstance(error, (ConnectionError, ConnectionTimeout)):
        return True
    return (
        isinstance(error, ApiError)
        and error.status_code in _RETRYABLE_STATUS_CODES
    )


def _request_timeout_until(deadline: float) -> float:
    remaining = deadline - time.monotonic()
    if remaining <= 0:
        raise _StartupRetryDeadlineExceeded
    return min(STARTUP_REQUEST_TIMEOUT_SECONDS, remaining)


def _ensure_index_once(deadline: float) -> None:
    if es_client.options(
        request_timeout=_request_timeout_until(deadline)
    ).indices.exists(index=INDEX_NAME):
        return

    es_client.options(
        request_timeout=_request_timeout_until(deadline)
    ).indices.create(
        index=INDEX_NAME,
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


def ensure_index() -> None:
    started_at = time.monotonic()
    deadline = started_at + STARTUP_RETRY_TIMEOUT_SECONDS
    attempt = 0
    last_error: Exception | None = None

    while True:
        attempt += 1
        try:
            _ensure_index_once(deadline)
            if attempt > 1:
                logger.info(
                    "Elasticsearch index initialization succeeded after %s attempts",
                    attempt,
                )
            return
        except _StartupRetryDeadlineExceeded:
            if last_error is None:
                raise
            logger.error(
                "Elasticsearch index initialization retry window exhausted after "
                "%.1f seconds and %s attempts; last error type=%s",
                time.monotonic() - started_at,
                attempt - 1,
                type(last_error).__name__,
            )
            raise last_error
        except Exception as error:
            if not _is_transient_elasticsearch_error(error):
                logger.error(
                    "Elasticsearch index initialization failed with a non-retryable "
                    "error type=%s",
                    type(error).__name__,
                )
                raise

            last_error = error
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                logger.error(
                    "Elasticsearch index initialization retry window exhausted "
                    "after %.1f seconds and %s attempts; last error type=%s",
                    time.monotonic() - started_at,
                    attempt,
                    type(error).__name__,
                )
                raise

            delay = min(
                STARTUP_RETRY_BASE_DELAY_SECONDS * (2 ** (attempt - 1)),
                STARTUP_RETRY_MAX_DELAY_SECONDS,
                remaining,
            )
            if delay >= remaining:
                logger.error(
                    "Elasticsearch index initialization retry window exhausted "
                    "after %.1f seconds and %s attempts; last error type=%s",
                    time.monotonic() - started_at,
                    attempt,
                    type(error).__name__,
                )
                raise

            logger.warning(
                "Elasticsearch index initialization attempt %s failed with "
                "transient error type=%s; retrying in %.1f seconds",
                attempt,
                type(error).__name__,
                delay,
            )
            time.sleep(delay)


def index_event(
    event_id: int,
    event_data: dict,
):

    es_client.index(
        index=INDEX_NAME,
        id=event_id,
        document=event_data,
    )


def search_events(
    user_id: int,
    query: str | None = None,
    severity: str | None = None,
    limit: int = 50,
):
    if not isinstance(user_id, int) or isinstance(user_id, bool):
        raise ValueError("user_id must be an integer")

    filter_clauses = [
        {
            "term": {
                "user_id": user_id
            }
        }
    ]

    must_clauses = []

    if query:

        must_clauses.append(
            {
                "match": {
                    "message": query
                }
            }
        )

    if severity:

        must_clauses.append(
            {
                "term": {
                    "severity": severity
                }
            }
        )

    bool_query = {"filter": filter_clauses}
    if must_clauses:
        bool_query["must"] = must_clauses

    body = {"query": {"bool": bool_query}}

    result = es_client.search(
        index=INDEX_NAME,
        body=body,
        size=limit,
    )

    return [
        hit["_source"]
        for hit in result["hits"]["hits"]
    ]