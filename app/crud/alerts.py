from sqlalchemy.orm import Session

from app.models.models import Alert
from app.models.models import AlertSeverity
from app.models.models import AlertType

from app.redis_client import get_redis
from app.constants import ALERT_CHANNEL

import json
import asyncio


def create_alert(
    db: Session,
    alert_type: AlertType,
    severity: AlertSeverity,
    source_identifier: str | None,
    description: str,
) -> Alert:
    alert = Alert(
        alert_type=alert_type,
        severity=severity,
        source_identifier=source_identifier,
        description=description,
    )

    db.add(alert)
    db.commit()
    db.refresh(alert)

    redis = get_redis()

    asyncio.run(
        redis.publish(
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
    )

    asyncio.run(redis.aclose())

    return alert


def get_alerts(
    db: Session,
):
    return (
        db.query(Alert)
        .order_by(Alert.created_at.desc())
        .all()
    )


def get_alert_by_id(
    db: Session,
    alert_id: int,
):
    return (
        db.query(Alert)
        .filter(Alert.id == alert_id)
        .first()
    )


def resolve_alert(
    db: Session,
    alert: Alert,
):
    alert.resolved = True

    db.commit()
    db.refresh(alert)

    return alert