from datetime import datetime
from datetime import timedelta
from datetime import timezone

from sqlalchemy.orm import Session

from app.crud.alerts import create_alert
from app.crud.alerts import lock_unresolved_alert_key
from app.models.models import AlertSeverity
from app.models.models import AlertType
from app.models.models import AuthenticationAttempt
from app.models.models import Event
from app.models.models import Alert

FAILED_LOGIN_MESSAGE = "failed_login"

BRUTE_FORCE_THRESHOLD = 11

BRUTE_FORCE_WINDOW_SECONDS = 60
SUSPICIOUS_AUTH_THRESHOLD = 50

SUCCESSFUL_LOGIN_MESSAGE = "successful_login"


def check_brute_force(
    db: Session,
    event: Event,
    commit: bool = True,
) -> Alert | None:

    if event.message != FAILED_LOGIN_MESSAGE:
        return None

    window_start = (
        datetime.now(timezone.utc)
        - timedelta(
            seconds=BRUTE_FORCE_WINDOW_SECONDS
        )
    )

    failed_attempts = (
        db.query(Event)
        .filter(
            Event.user_id == event.user_id,
            Event.source == event.source,
            Event.message == FAILED_LOGIN_MESSAGE,
            Event.timestamp >= window_start,
        )
        .count()
    )

    if failed_attempts < BRUTE_FORCE_THRESHOLD:
        return None

    lock_unresolved_alert_key(
        db, event.user_id, AlertType.BRUTE_FORCE, event.source
    )
    existing_alert = (
        db.query(Alert)
        .filter(
            Alert.user_id == event.user_id,
            Alert.alert_type == AlertType.BRUTE_FORCE,
            Alert.source_identifier == event.source,
            Alert.resolved == False,
        )
        .first()
    )

    if existing_alert:
        return None

    return create_alert(
        db=db,
        user_id=event.user_id,
        alert_type=AlertType.BRUTE_FORCE,
        severity=AlertSeverity.HIGH,
        source_identifier=event.source,
        commit=commit,
        description=(
            f"Detected {failed_attempts} failed login attempts "
            f"from {event.source} within "
            f"{BRUTE_FORCE_WINDOW_SECONDS} seconds"
        ),
    )


def check_suspicious_auth(
    db: Session,
    event: Event,
    commit: bool = True,
) -> Alert | None:

    if event.message != SUCCESSFUL_LOGIN_MESSAGE:
        return None

    window_start = (
        datetime.now(timezone.utc)
        - timedelta(hours=24)
    )

    failed_attempts = (
        db.query(Event)
        .filter(
            Event.user_id == event.user_id,
            Event.source == event.source,
            Event.message == FAILED_LOGIN_MESSAGE,
            Event.timestamp >= window_start,
        )
        .count()
    )

    if failed_attempts < SUSPICIOUS_AUTH_THRESHOLD:
        return None


    lock_unresolved_alert_key(
        db, event.user_id, AlertType.SUSPICIOUS_AUTH, event.source
    )
    existing_alert = (
        db.query(Alert)
        .filter(
            Alert.user_id == event.user_id,
            Alert.alert_type == AlertType.SUSPICIOUS_AUTH,
            Alert.source_identifier == event.source,
            Alert.resolved == False,
        )
        .first()
    )

    if existing_alert:
        return None

    return create_alert(
        db=db,
        user_id=event.user_id,
        alert_type=AlertType.SUSPICIOUS_AUTH,
        severity=AlertSeverity.CRITICAL,
        source_identifier=event.source,
        commit=commit,
        description=(
            f"Detected successful login after "
            f"{failed_attempts} failed login attempts "
            f"from {event.source}"
        ),
    )


def check_authentication_attempt(
    db: Session,
    attempt: AuthenticationAttempt,
    commit: bool = True,
) -> Alert | None:
    if attempt.outcome == "FAILURE":
        window_start = attempt.created_at - timedelta(
            seconds=BRUTE_FORCE_WINDOW_SECONDS
        )
        failed_attempts = (
            db.query(AuthenticationAttempt)
            .filter(
                AuthenticationAttempt.user_id == attempt.user_id,
                AuthenticationAttempt.source == attempt.source,
                AuthenticationAttempt.outcome == "FAILURE",
                AuthenticationAttempt.created_at >= window_start,
                AuthenticationAttempt.created_at <= attempt.created_at,
            )
            .count()
        )
        if failed_attempts < BRUTE_FORCE_THRESHOLD:
            return None

        owner_filter = (
            Alert.user_id.is_(None)
            if attempt.user_id is None
            else Alert.user_id == attempt.user_id
        )
        lock_unresolved_alert_key(
            db,
            attempt.user_id if attempt.user_id is not None else 0,
            AlertType.BRUTE_FORCE,
            attempt.source,
        )
        existing_alert = (
            db.query(Alert)
            .filter(
                owner_filter,
                Alert.alert_type == AlertType.BRUTE_FORCE,
                Alert.source_identifier == attempt.source,
                Alert.resolved.is_(False),
            )
            .first()
        )
        if existing_alert is not None:
            return None

        description = (
            f"Detected {failed_attempts} failed login attempts from "
            f"{attempt.source} within {BRUTE_FORCE_WINDOW_SECONDS} seconds"
        )
        if attempt.user_id is None:
            alert = Alert(
                user_id=None,
                alert_type=AlertType.BRUTE_FORCE,
                severity=AlertSeverity.HIGH,
                source_identifier=attempt.source,
                description=(
                    "Unknown-username authentication failures. " + description
                ),
            )
            db.add(alert)
            db.flush()
            if commit:
                db.commit()
                db.refresh(alert)
            return alert

        return create_alert(
            db=db,
            user_id=attempt.user_id,
            alert_type=AlertType.BRUTE_FORCE,
            severity=AlertSeverity.HIGH,
            source_identifier=attempt.source,
            description=description,
            commit=commit,
        )

    if attempt.outcome != "SUCCESS" or attempt.user_id is None:
        return None

    window_start = attempt.created_at - timedelta(hours=24)
    failed_attempts = (
        db.query(AuthenticationAttempt)
        .filter(
            AuthenticationAttempt.user_id == attempt.user_id,
            AuthenticationAttempt.source == attempt.source,
            AuthenticationAttempt.outcome == "FAILURE",
            AuthenticationAttempt.created_at >= window_start,
            AuthenticationAttempt.created_at <= attempt.created_at,
        )
        .count()
    )
    if failed_attempts < SUSPICIOUS_AUTH_THRESHOLD:
        return None

    lock_unresolved_alert_key(
        db, attempt.user_id, AlertType.SUSPICIOUS_AUTH, attempt.source
    )
    existing_alert = (
        db.query(Alert)
        .filter(
            Alert.user_id == attempt.user_id,
            Alert.alert_type == AlertType.SUSPICIOUS_AUTH,
            Alert.source_identifier == attempt.source,
            Alert.resolved.is_(False),
        )
        .first()
    )
    if existing_alert is not None:
        return None

    return create_alert(
        db=db,
        user_id=attempt.user_id,
        alert_type=AlertType.SUSPICIOUS_AUTH,
        severity=AlertSeverity.CRITICAL,
        source_identifier=attempt.source,
        description=(
            f"Detected successful login after {failed_attempts} failed "
            f"login attempts from {attempt.source}"
        ),
        commit=commit,
    )


def run_all_rules(
    db: Session,
    event: Event,
    commit: bool = True,
) -> list[Alert]:
    created_alerts: list[Alert] = []

    for rule in (
        check_brute_force,
        check_suspicious_auth,
    ):
        alert = rule(
            db=db,
            event=event,
            commit=commit,
        )
        if alert is not None:
            created_alerts.append(alert)

    return created_alerts