from datetime import datetime
from datetime import timezone
from uuid import uuid4

from sqlalchemy.orm import Session

from app.models.models import Event
from app.models.models import EventRedrive
from app.models.models import OutboxMessage
from app.reliability import EVENT_DEAD_LETTER
from app.reliability import EVENT_PENDING
from app.reliability import OUTBOX_DEAD_LETTER
from app.reliability import OUTBOX_PENDING
from app.reliability import PROCESS_EVENT


def _record_redrive(
    db: Session,
    event: Event | None,
    actor_user_id: int,
    actor_username: str,
    outbox_message: OutboxMessage | None,
) -> None:
    db.add(
        EventRedrive(
            event_id=event.id if event else None,
            outbox_message_id=outbox_message.id if outbox_message else None,
            actor_user_id=actor_user_id,
            actor_username=actor_username,
            prior_processing_attempts=(
                event.processing_attempts_total if event else 0
            ),
            prior_outbox_attempts=(
                outbox_message.attempt_count if outbox_message else 0
            ),
        )
    )


def _reset_event_for_redrive(event: Event) -> None:
    event.processing_status = EVENT_PENDING
    event.processing_attempts = 0
    event.next_retry_at = None
    event.processing_started_at = None
    event.processing_lease_until = None
    event.processing_token = None
    event.processed_at = None
    event.last_processing_error = None


def _requeue_outbox_message(message: OutboxMessage) -> None:
    message.status = OUTBOX_PENDING
    message.available_at = datetime.now(timezone.utc)
    message.dispatched_at = None
    message.attempt_count = 0
    message.lease_until = None
    message.claim_token = None
    message.last_error = None


def redrive_dead_letter_event(
    db: Session,
    event_id: int,
    actor_user_id: int,
    actor_username: str,
) -> Event:
    try:
        event = (
            db.query(Event)
            .filter(Event.id == event_id)
            .with_for_update()
            .first()
        )
        if event is None:
            raise LookupError("Event not found")
        if event.processing_status != EVENT_DEAD_LETTER:
            raise ValueError("Event is not dead-lettered")

        process_message = (
            db.query(OutboxMessage)
            .filter(
                OutboxMessage.event_id == event.id,
                OutboxMessage.kind == PROCESS_EVENT,
                OutboxMessage.status == OUTBOX_DEAD_LETTER,
            )
            .order_by(OutboxMessage.id.desc())
            .with_for_update()
            .first()
        )
        _record_redrive(
            db,
            event,
            actor_user_id,
            actor_username,
            process_message,
        )
        _reset_event_for_redrive(event)
        if process_message is None:
            process_message = OutboxMessage(
                event_id=event.id,
                kind=PROCESS_EVENT,
                dedupe_key=f"event:{event.id}:admin-redrive:{uuid4()}",
                status=OUTBOX_PENDING,
                available_at=datetime.now(timezone.utc),
            )
            db.add(process_message)
        else:
            _requeue_outbox_message(process_message)
        db.commit()
        db.refresh(event)
        return event
    except Exception:
        db.rollback()
        raise


def redrive_dead_letter_outbox(
    db: Session,
    outbox_id: int,
    actor_user_id: int,
    actor_username: str,
) -> OutboxMessage:
    try:
        message = (
            db.query(OutboxMessage)
            .filter(OutboxMessage.id == outbox_id)
            .with_for_update()
            .first()
        )
        if message is None:
            raise LookupError("Outbox message not found")
        if message.status != OUTBOX_DEAD_LETTER:
            raise ValueError("Outbox message is not dead-lettered")

        event = None
        if message.event_id is not None:
            event = (
                db.query(Event)
                .filter(Event.id == message.event_id)
                .with_for_update()
                .first()
            )
            if event is None:
                raise LookupError("Outbox message event not found")
        elif message.kind != "PUBLISH_ALERT" or message.alert_id is None:
            raise ValueError("Eventless outbox message is not eligible for redrive")

        if (
            message.kind == PROCESS_EVENT
            and (
                event is None
                or event.processing_status != EVENT_DEAD_LETTER
            )
        ):
            raise ValueError("Event is not eligible for processing redrive")

        _record_redrive(
            db,
            event,
            actor_user_id,
            actor_username,
            message,
        )
        if message.kind == PROCESS_EVENT and event is not None:
            _reset_event_for_redrive(event)
        _requeue_outbox_message(message)
        db.commit()
        db.refresh(message)
        return message
    except Exception:
        db.rollback()
        raise


def list_dead_letters(db: Session, limit: int) -> dict[str, list[dict]]:
    from app.reliability import safe_error_message

    events = (
        db.query(Event)
        .filter(Event.processing_status == EVENT_DEAD_LETTER)
        .order_by(Event.id)
        .limit(limit)
        .all()
    )
    messages = (
        db.query(OutboxMessage)
        .filter(OutboxMessage.status == OUTBOX_DEAD_LETTER)
        .order_by(OutboxMessage.id)
        .limit(limit)
        .all()
    )

    def safe_error(value: str | None) -> str | None:
        if value is None:
            return None
        return safe_error_message(RuntimeError(value)).removeprefix(
            "RuntimeError: "
        )

    return {
        "events": [
            {
                "event_id": event.id,
                "status": event.processing_status,
                "attempts": event.processing_attempts_total,
                "last_error": safe_error(event.last_processing_error),
            }
            for event in events
        ],
        "outbox": [
            {
                "outbox_id": message.id,
                "event_id": message.event_id,
                "kind": message.kind,
                "attempts": message.attempt_count,
                "last_error": safe_error(message.last_error),
            }
            for message in messages
        ],
    }
