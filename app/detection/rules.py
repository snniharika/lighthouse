from datetime import datetime
from datetime import timezone

from sqlalchemy.orm import Session

from app.crud.alerts import create_alert
from app.models.models import AlertSeverity
from app.models.models import AlertType
from app.models.models import Event


FAILED_LOGIN_MESSAGE = "failed_login"

BRUTE_FORCE_THRESHOLD = 10


def check_brute_force(
    db: Session,
    event: Event,
) -> None:

    if event.message != FAILED_LOGIN_MESSAGE:
        return

    failed_attempts = (
        db.query(Event)
        .filter(
            Event.message == FAILED_LOGIN_MESSAGE
        )
        .count()
    )

    if failed_attempts != BRUTE_FORCE_THRESHOLD:
        return

    create_alert(
        db=db,
        alert_type=AlertType.BRUTE_FORCE,
        severity=AlertSeverity.HIGH,
        source_identifier=event.source,
        description=(
            f"Detected {failed_attempts} failed login attempts"
        ),
    )


def run_all_rules(
    db: Session,
    event: Event,
) -> None:

    check_brute_force(
        db=db,
        event=event,
    )