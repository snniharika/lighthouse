from sqlalchemy.orm import Session
from app.models.models import Event
from datetime import datetime


def create_event(
    db: Session,
    source: str,
    severity: str,
    message: str,
    user_id: int,
):
    event = Event(
        source=source,
        severity=severity,
        message=message,
        user_id=user_id,
    )

    db.add(event)
    db.commit()
    db.refresh(event)

    return event


def get_all_events(
    db: Session,
):
    return db.query(
        Event
    ).all()


def get_event_by_id(
    db: Session,
    event_id: int,
):
    return (
        db.query(Event)
        .filter(Event.id == event_id)
        .first()
    )


def get_events_by_user(
    db: Session,
    user_id: int,
    severity: str | None = None,
    source: str | None = None,
    start_time: datetime | None = None,
    end_time: datetime | None = None,
    skip: int = 0,
    limit: int = 20,
):
    query = (
        db.query(Event)
        .filter(
            Event.user_id == user_id
        )
    )

    if severity:
        query = query.filter(
            Event.severity == severity
        )

    if source:
        query = query.filter(
            Event.source == source
        )

    if start_time:
        query = query.filter(
            Event.timestamp >= start_time
        )

    if end_time:
        query = query.filter(
            Event.timestamp <= end_time
        )

    return (
        query
        .order_by(
            Event.timestamp.desc()
        )
        .offset(skip)
        .limit(limit)
        .all()
    )