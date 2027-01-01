from dotenv import load_dotenv

from elasticsearch import Elasticsearch

import os


load_dotenv()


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


def ensure_index():

    if es_client.indices.exists(
        index=INDEX_NAME
    ):
        return

    es_client.indices.create(
        index=INDEX_NAME,
        mappings={
            "properties": {

                "source": {
                    "type": "keyword"
                },

                "severity": {
                    "type": "keyword"
                },

                "message": {
                    "type": "text"
                },

                "timestamp": {
                    "type": "date"
                },

                "user_id": {
                    "type": "integer"
                },

                "metadata": {
                    "type": "object"
                }

            }
        },
    )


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