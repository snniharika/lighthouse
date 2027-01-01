from sqlalchemy.orm import Session

from app.models.models import Alert
from app.models.models import AlertSeverity
from app.models.models import AlertType

from app.redis_client import get_redis

import json

from sqlalchemy import func
from sqlalchemy import text


def lock_unresolved_alert_key(
    db: Session,
    user_id: int,
    alert_type: AlertType,
    source_identifier: str,
) -> None:
    if db.get_bind().dialect.name != "postgresql":
        return

    key = f"{user_id}:{alert_type.value}:{source_identifier}"
    db.execute(
        text("SELECT pg_advisory_xact_lock(hashtextextended(:alert_key, 0))"),
        {"alert_key": key},
    )

def _validate_user_id(user_id: int) -> None:
    if not isinstance(user_id, int) or isinstance(user_id, bool):
        raise ValueError("user_id must be an integer")


def create_alert(
    db: Session,
    user_id: int,
    alert_type: AlertType,
    severity: AlertSeverity,
    source_identifier: str | None,
    description: str,
    commit: bool = True,
) -> Alert:
    _validate_user_id(user_id)

    alert = Alert(
        user_id=user_id,
        alert_type=alert_type,
        severity=severity,
        source_identifier=source_identifier,
        description=description,
    )

    db.add(alert)
    db.flush()
    if commit:
        db.commit()
        db.refresh(alert)

    return alert


def get_alerts(
    db: Session,
    user_id: int,
    skip: int = 0,
    limit: int = 20,
):
    _validate_user_id(user_id)

    return (
        db.query(Alert)
        .filter(Alert.user_id == user_id)
        .order_by(Alert.created_at.desc(), Alert.id.desc())
        .offset(skip)
        .limit(limit)
        .all()
    )


def get_alert_by_id(
    db: Session,
    alert_id: int,
    user_id: int,
):
    _validate_user_id(user_id)

    return (
        db.query(Alert)
        .filter(
            Alert.id == alert_id,
            Alert.user_id == user_id,
        )
        .first()
    )


def resolve_alert(
    db: Session,
    alert: Alert,
    user_id: int,
):
    _validate_user_id(user_id)

    if alert.user_id is None or alert.user_id != user_id:
        raise ValueError("Alert does not belong to the specified user")

    alert.resolved = True

    db.commit()
    db.refresh(alert)

    return alert


def get_alert_stats(
    db: Session,
    user_id: int,
):
    _validate_user_id(user_id)

    base_query = db.query(Alert).filter(Alert.user_id == user_id)

    total_alerts = base_query.count()

    resolved_alerts = (
        base_query
        .filter(Alert.resolved == True)
        .count()
    )

    unresolved_alerts = (
        base_query
        .filter(Alert.resolved == False)
        .count()
    )

    high_severity_alerts = (
        base_query
        .filter(
            Alert.severity == AlertSeverity.HIGH
        )
        .count()
    )

    critical_severity_alerts = (
        base_query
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