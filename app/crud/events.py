from sqlalchemy.orm import Session
from app.models.models import Event
from app.models.models import OutboxMessage
from app.reliability import OUTBOX_PENDING
from app.reliability import PROCESS_EVENT
from app.reliability import EVENT_PENDING
from app.reliability import PUBLISH_EVENT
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
        processing_status=EVENT_PENDING,
    )

    try:
        db.add(event)
        db.flush()
        db.add(
            OutboxMessage(
                event_id=event.id,
                kind=PROCESS_EVENT,
                dedupe_key=f"event:{event.id}:process:0",
                status=OUTBOX_PENDING,
            )
        )
        db.add(
            OutboxMessage(
                event_id=event.id,
                kind=PUBLISH_EVENT,
                dedupe_key=f"event:{event.id}:publish",
                status=OUTBOX_PENDING,
            )
        )
        db.commit()
    except Exception:
        db.rollback()
        raise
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
    user_id: int,
):
    return (
        db.query(Event)
        .filter(
            Event.id == event_id,
            Event.user_id == user_id,
        )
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