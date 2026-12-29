from celery import Celery

import os


REDIS_URL = os.getenv(
    "REDIS_URL",
    "redis://localhost:6379",
)


celery_app = Celery(
    "lighthouse_worker",
    broker=REDIS_URL,
    backend=REDIS_URL,
    include=["app.tasks"],
)


celery_app.conf.update(
    task_serializer="json",
    accept_content=["json"],
    result_serializer="json",
    timezone="UTC",
    enable_utc=True,
    task_track_started=True,
    broker_connection_timeout=30,
    broker_transport_options={
        "socket_connect_timeout": 30,
        "socket_timeout": 30,
    },
)

celery_app.conf.beat_schedule = {
    "alert-summary-every-5-minutes": {
        "task": "app.tasks.generate_alert_summary",
        "schedule": 300.0,
    },
    "dispatch-outbox-every-5-seconds": {
        "task": "app.tasks.dispatch_outbox",
        "schedule": 5.0,
    },
    "recover-event-pipeline-every-30-seconds": {
        "task": "app.tasks.recover_pipeline_state",
        "schedule": 30.0,
    },
}