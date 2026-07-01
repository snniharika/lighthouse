import time


from app.celery_app import celery_app
from app.es_client import index_event
from app.database import SessionLocal

from app.models.models import Event
from app.models.models import Alert

from app.detection.rules import run_all_rules

from app.redis_client import get_redis

from app.constants import ALERT_CHANNEL
from app.constants import ALERT_SUMMARY_CHANNEL

from datetime import datetime
from datetime import timedelta

import asyncio
import json


@celery_app.task(
    name="app.tasks.process_event"
)
def process_event(
    event_id: int,
    queued_at: float,
):
    processing_start = time.perf_counter()

    db = SessionLocal()

    try:
        event = (
            db.query(Event)
            .filter(
                Event.id == event_id
            )
            .first()
        )

        if not event:
            return

        alert_count_before = (
            db.query(Alert)
            .count()
        )

        run_all_rules(
            db=db,
            event=event,
        )

        index_event(
            event_id=event.id,
            event_data={
                "source": event.source,
                "severity": event.severity,
                "message": event.message,
                "timestamp": event.timestamp.isoformat(),
                "user_id": event.user_id,
            },
        )

        alert_count_after = (
            db.query(Alert)
            .count()
        )

        if alert_count_after > alert_count_before:

            new_alert = (
                db.query(Alert)
                .order_by(Alert.id.desc())
                .first()
            )

            if new_alert:
                asyncio.run(
                    publish_alert(
                        new_alert
                    )
                )

        processing_end = time.perf_counter()

        processing_latency_ms = (
            processing_end - processing_start
        ) * 1000

        end_to_end_latency_ms = (
            time.time() - queued_at
        ) * 1000

        print(
    f"[BENCHMARK] "
    f"event={event.id} "
    f"processing={processing_latency_ms:.3f}ms "
    f"end_to_end={end_to_end_latency_ms:.3f}ms"
    )

    finally:
        db.close()


async def publish_alert(
    alert: Alert,
):
    redis = get_redis()

    try:
        await redis.publish(
            ALERT_CHANNEL,
            json.dumps(
                {
                    "id": alert.id,
                    "alert_type": alert.alert_type.value,
                    "severity": alert.severity.value,
                    "source_identifier": alert.source_identifier,
                    "description": alert.description,
                    "created_at": alert.created_at.isoformat(),
                    "resolved": alert.resolved,
                }
            ),
        )

    finally:
        await redis.aclose()


@celery_app.task(
    name="app.tasks.generate_alert_summary"
)
def generate_alert_summary():

    db = SessionLocal()

    try:

        five_minutes_ago = (
            datetime.utcnow()
            - timedelta(minutes=5)
        )

        recent_alerts = (
            db.query(Alert)
            .filter(
                Alert.created_at >= five_minutes_ago
            )
            .all()
        )

        summary = {
            "total_alerts": len(recent_alerts),
            "high": 0,
            "critical": 0,
            "generated_at": (
                datetime.utcnow()
                .isoformat()
            ),
        }

        for alert in recent_alerts:

            if alert.severity.value == "HIGH":
                summary["high"] += 1

            elif alert.severity.value == "CRITICAL":
                summary["critical"] += 1

        asyncio.run(
            publish_alert_summary(
                summary
            )
        )

        return summary

    finally:
        db.close()


async def publish_alert_summary(
    summary: dict,
):
    redis = get_redis()

    try:

        await redis.publish(
            ALERT_SUMMARY_CHANNEL,
            json.dumps(summary),
        )

    finally:
        await redis.aclose()