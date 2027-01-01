from sqlalchemy.orm import Session

from app.models.models import AuthenticationAttempt
from app.models.models import Event
from app.models.models import OutboxMessage
from app.reliability import EVENT_PENDING
from app.reliability import OUTBOX_PENDING
from app.reliability import PROCESS_AUTH_ATTEMPT
from app.reliability import PROCESS_EVENT
from app.reliability import PUBLISH_EVENT


def record_authentication_attempt(
    db: Session,
    source: str,
    outcome: str,
    user_id: int | None = None,
) -> AuthenticationAttempt:
    if outcome not in ("FAILURE", "SUCCESS"):
        raise ValueError("outcome must be FAILURE or SUCCESS")
    if outcome == "SUCCESS" and user_id is None:
        raise ValueError("successful authentication requires an owning user")

    try:
        attempt = AuthenticationAttempt(
            user_id=user_id,
            source=source,
            outcome=outcome,
        )
        db.add(attempt)
        db.flush()
        db.add(
            OutboxMessage(
                authentication_attempt_id=attempt.id,
                kind=PROCESS_AUTH_ATTEMPT,
                dedupe_key=f"authentication-attempt:{attempt.id}:process",
                status=OUTBOX_PENDING,
            )
        )

        if user_id is not None:
            succeeded = outcome == "SUCCESS"
            event = Event(
                user_id=user_id,
                source=source,
                severity="MEDIUM" if succeeded else "HIGH",
                message="successful_login" if succeeded else "failed_login",
                event_metadata={
                    "event_category": "authentication",
                    "event_type": (
                        "authentication_success"
                        if succeeded
                        else "authentication_failure"
                    ),
                    "outcome": "success" if succeeded else "failure",
                },
                processing_status=EVENT_PENDING,
            )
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

        db.commit()
        db.refresh(attempt)
        return attempt
    except Exception:
        db.rollback()
        raise
