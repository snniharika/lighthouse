from sqlalchemy.orm import Session
from sqlalchemy.exc import IntegrityError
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
    timestamp: datetime | None = None,
    metadata: dict | None = None,
    idempotency_key: str | None = None,
):
    return create_events(
        db=db,
        events=[
            {
                "source": source,
                "severity": severity,
                "message": message,
                "timestamp": timestamp,
                "metadata": metadata,
                "idempotency_key": idempotency_key,
            }
        ],
        user_id=user_id,
    )[0]


def create_events(
    db: Session,
    events: list[dict],
    user_id: int,
):
    stored_events = []
    try:
        for event_data in events:
            idempotency_key = event_data.get("idempotency_key")
            if idempotency_key:
                existing = (
                    db.query(Event)
                    .filter(
                        Event.user_id == user_id,
                        Event.idempotency_key == idempotency_key,
                    )
                    .first()
                )
                if existing is not None:
                    stored_events.append(existing)
                    continue

            try:
                with db.begin_nested():
                    event_values = {
                        "source": event_data["source"],
                        "severity": event_data["severity"],
                        "message": event_data["message"],
                        "event_metadata": event_data.get("metadata"),
                        "idempotency_key": idempotency_key,
                        "user_id": user_id,
                        "processing_status": EVENT_PENDING,
                    }
                    if event_data.get("timestamp") is not None:
                        event_values["timestamp"] = event_data["timestamp"]
                    event = Event(**event_values)
                    db.add(event)
                    db.flush()
                    db.add_all(
                        [
                            OutboxMessage(
                                event_id=event.id,
                                kind=PROCESS_EVENT,
                                dedupe_key=f"event:{event.id}:process:0",
                                status=OUTBOX_PENDING,
                            ),
                            OutboxMessage(
                                event_id=event.id,
                                kind=PUBLISH_EVENT,
                                dedupe_key=f"event:{event.id}:publish",
                                status=OUTBOX_PENDING,
                            ),
                        ]
                    )
                    db.flush()
            except IntegrityError:
                if not idempotency_key:
                    raise
                existing = (
                    db.query(Event)
                    .filter(
                        Event.user_id == user_id,
                        Event.idempotency_key == idempotency_key,
                    )
                    .first()
                )
                if existing is None:
                    raise
                stored_events.append(existing)
            else:
                stored_events.append(event)

        db.commit()
    except Exception:
        db.rollback()
        raise

    for event in stored_events:
        db.refresh(event)
    return stored_events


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
            Event.timestamp.desc(),
            Event.id.desc(),
        )
        .offset(skip)
        .limit(limit)
        .all()
    )