import time


from app.celery_app import celery_app
from app.es_client import index_event
from app.database import SessionLocal

from app.models.models import Event
from app.models.models import Alert

from app.detection.rules import run_all_rules

from app.redis_client import get_redis

from app.constants import user_alert_channel
from app.constants import user_alert_summary_channel

from datetime import datetime
from datetime import timedelta
from datetime import timezone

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

        created_alerts = run_all_rules(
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

        for new_alert in created_alerts:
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
    if alert.user_id is None:
        return

    redis = get_redis()

    try:
        await redis.publish(
            user_alert_channel(alert.user_id),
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
        now = datetime.now(timezone.utc)
        five_minutes_ago = now - timedelta(minutes=5)

        recent_alerts = (
            db.query(Alert)
            .filter(
                Alert.created_at >= five_minutes_ago,
                Alert.user_id.isnot(None),
            )
            .all()
        )

        summaries: dict[int, dict] = {}
        generated_at = now.isoformat()

        for alert in recent_alerts:
            summary = summaries.setdefault(
                alert.user_id,
                {
                    "total_alerts": 0,
                    "high": 0,
                    "critical": 0,
                    "generated_at": generated_at,
                },
            )
            summary["total_alerts"] += 1

            if alert.severity.value == "HIGH":
                summary["high"] += 1
            elif alert.severity.value == "CRITICAL":
                summary["critical"] += 1

        for user_id, summary in summaries.items():
            asyncio.run(
                publish_alert_summary(
                    user_id,
                    summary,
                )
            )

        return summaries

    finally:
        db.close()


async def publish_alert_summary(
    user_id: int,
    summary: dict,
):
    redis = get_redis()

    try:
        await redis.publish(
            user_alert_summary_channel(user_id),
            json.dumps(summary),
        )

    finally:
        await redis.aclose()