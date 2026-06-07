from sqlalchemy.orm import Session
from app.models.models import Event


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
):
    return (
        db.query(Event)
        .filter(Event.user_id == user_id)
        .order_by(Event.timestamp.desc())
        .all()
    )


def get_event_by_id(
    db: Session,
    event_id: int,
):
    return (
        db.query(Event)
        .filter(Event.id == event_id)
        .first()
    )