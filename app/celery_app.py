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
)

celery_app.conf.beat_schedule = {
    "alert-summary-every-5-minutes": {
        "task": "app.tasks.generate_alert_summary",
        "schedule": 300.0,
    },
}