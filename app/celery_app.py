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
    worker_prefetch_multiplier=1,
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
    "dispatch-outbox-every-second": {
        "task": "app.tasks.dispatch_outbox",
        "schedule": 1.0,
    },
    "recover-event-pipeline-every-30-seconds": {
        "task": "app.tasks.recover_pipeline_state",
        "schedule": 30.0,
    },
    "reconcile-stranded-process-events-every-60-seconds": {
        "task": "app.tasks.reconcile_stranded_process_events",
        "schedule": 60.0,
    },
}