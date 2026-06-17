from sqlalchemy.orm import Session

from app.models.models import Alert
from app.models.models import AlertSeverity
from app.models.models import AlertType

from app.redis_client import get_redis
from app.constants import ALERT_CHANNEL

import json
import asyncio
from sqlalchemy import func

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


def get_alert_stats(
    db: Session,
):
    total_alerts = db.query(Alert).count()

    resolved_alerts = (
        db.query(Alert)
        .filter(Alert.resolved == True)
        .count()
    )

    unresolved_alerts = (
        db.query(Alert)
        .filter(Alert.resolved == False)
        .count()
    )

    high_severity_alerts = (
        db.query(Alert)
        .filter(
            Alert.severity == AlertSeverity.HIGH
        )
        .count()
    )

    critical_severity_alerts = (
        db.query(Alert)
        .filter(
            Alert.severity == AlertSeverity.CRITICAL
        )
        .count()
    )

    return {
        "total_alerts": total_alerts,
        "resolved_alerts": resolved_alerts,
        "unresolved_alerts": unresolved_alerts,
        "high_severity_alerts": high_severity_alerts,
        "critical_severity_alerts": critical_severity_alerts,
    }