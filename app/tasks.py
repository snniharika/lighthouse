from app.celery_app import celery_app

from app.database import SessionLocal

from app.models.models import Event
from app.models.models import Alert

from app.detection.rules import run_all_rules

from app.redis_client import get_redis

from app.constants import ALERT_CHANNEL

import asyncio
import json


@celery_app.task(
    name="app.tasks.process_event"
)
def process_event(
    event_id: int,
):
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