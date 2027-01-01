import asyncio
from concurrent.futures import ThreadPoolExecutor
from concurrent.futures import as_completed
from datetime import datetime
from datetime import timedelta
from datetime import timezone
import json
import logging
import time
from uuid import uuid4

from sqlalchemy import exists
from sqlalchemy import or_

from app.celery_app import celery_app
from app.constants import user_alert_channel
from app.constants import user_alert_summary_channel
from app.constants import user_event_channel
from app.database import SessionLocal
from app.detection.rules import run_all_rules
from app.es_client import index_event
from app.models.models import Alert
from app.models.models import AlertSeverity
from app.models.models import AuthenticationAttempt
from app.models.models import Event
from app.models.models import OutboxMessage
from app.models.models import User
from app.pipeline_metrics import ELASTICSEARCH_INDEX_FAILURES
from app.pipeline_metrics import EVENT_PROCESSING_DURATION
from app.pipeline_metrics import EVENTS_DEAD_LETTERED
from app.pipeline_metrics import EVENTS_FAILED
from app.pipeline_metrics import EVENTS_PROCESSED
from app.pipeline_metrics import OUTBOX_DISPATCH_DURATION
from app.pipeline_metrics import OUTBOX_DISPATCH_FAILURES
from app.pipeline_metrics import OUTBOX_DISPATCHED as OUTBOX_DISPATCHED_METRIC
from app.pipeline_metrics import OUTBOX_DEAD_LETTERED as OUTBOX_DEAD_LETTERED_METRIC
from app.pipeline_metrics import PROCESS_EVENT_RECONCILIATION_EVENTS_EXAMINED
from app.pipeline_metrics import PROCESS_EVENT_RECONCILIATION_EVENTS_RECOVERED
from app.pipeline_metrics import PROCESS_EVENT_RECONCILIATION_FAILURES
from app.pipeline_metrics import RECOVERY_OPERATIONS
from app.pipeline_metrics import REDIS_PUBLICATION_FAILURES
from app.pipeline_metrics import RETRY_ATTEMPTS
from app.redis_client import get_redis
from app.reliability import EVENT_DEAD_LETTER
from app.reliability import EVENT_FAILED
from app.reliability import EVENT_MAX_ATTEMPTS
from app.reliability import EVENT_PENDING
from app.reliability import EVENT_PROCESSING
from app.reliability import EVENT_PROCESSING_LEASE_SECONDS
from app.reliability import EVENT_PROCESSED
from app.reliability import EVENT_RETRY_BASE_SECONDS
from app.reliability import EVENT_RETRY_MAX_SECONDS
from app.reliability import INDEX_EVENT
from app.reliability import is_retryable_error
from app.reliability import OUTBOX_BATCH_SIZE
from app.reliability import OUTBOX_DEAD_LETTER
from app.reliability import OUTBOX_DISPATCHED
from app.reliability import OUTBOX_DISPATCH_CONCURRENCY
from app.reliability import OUTBOX_LEASE_SECONDS
from app.reliability import OUTBOX_MAX_ATTEMPTS
from app.reliability import OUTBOX_NETWORK_TIMEOUT_SECONDS
from app.reliability import OUTBOX_PENDING
from app.reliability import OUTBOX_PROCESSING
from app.reliability import OUTBOX_RETRY_BASE_SECONDS
from app.reliability import OUTBOX_RETRY_MAX_SECONDS
from app.reliability import PROCESS_EVENT_RECONCILIATION_GRACE_SECONDS
from app.reliability import PROCESS_EVENT
from app.reliability import PROCESS_AUTH_ATTEMPT
from app.reliability import PUBLISH_ALERT
from app.reliability import PUBLISH_EVENT
from app.reliability import RECOVERY_BATCH_SIZE
from app.reliability import retry_delay_seconds
from app.reliability import safe_error_message

logger = logging.getLogger(__name__)


def _event_payload(event: Event) -> dict:
    return {
        "id": event.id,
        "source": event.source,
        "severity": event.severity,
        "message": event.message,
        "timestamp": event.timestamp.isoformat(),
        "user_id": event.user_id,
        "metadata": event.event_metadata,
    }


def _alert_payload(alert: Alert) -> dict:
    return {
        "id": alert.id,
        "alert_type": alert.alert_type.value,
        "severity": alert.severity.value,
        "source_identifier": alert.source_identifier,
        "description": alert.description,
        "created_at": alert.created_at.isoformat(),
        "resolved": alert.resolved,
    }


def _is_after(value: datetime | None, cutoff: datetime) -> bool:
    if value is None:
        return False
    if value.tzinfo is None:
        value = value.replace(tzinfo=timezone.utc)
    return value > cutoff


def _add_outbox_message(
    db,
    event_id: int,
    kind: str,
    dedupe_key: str,
    alert_id: int | None = None,
    available_at: datetime | None = None,
) -> None:
    db.add(
        OutboxMessage(
            event_id=event_id,
            alert_id=alert_id,
            kind=kind,
            dedupe_key=dedupe_key,
            status=OUTBOX_PENDING,
            available_at=available_at or datetime.now(timezone.utc),
        )
    )


def _claim_event_for_processing(event_id: int) -> str | None:
    db = SessionLocal()
    now = datetime.now(timezone.utc)
    try:
        event = (
            db.query(Event)
            .filter(Event.id == event_id)
            .with_for_update(skip_locked=True)
            .first()
        )
        if event is None or event.processing_status in (
            EVENT_PROCESSED,
            EVENT_DEAD_LETTER,
        ):
            db.rollback()
            return None

        if event.processing_status == EVENT_PROCESSING:
            if _is_after(event.processing_lease_until, now):
                db.rollback()
                return None
            dead_lettered, retry_scheduled = _record_expired_event_claim(
                db, event, now
            )
            db.commit()
            EVENTS_FAILED.inc()
            if retry_scheduled:
                RETRY_ATTEMPTS.labels(pipeline="event").inc()
            if dead_lettered:
                EVENTS_DEAD_LETTERED.inc()
            return None

        if _is_after(event.next_retry_at, now):
            db.rollback()
            return None

        if event.processing_attempts >= EVENT_MAX_ATTEMPTS:
            event.processing_status = EVENT_DEAD_LETTER
            event.processing_token = None
            event.processing_lease_until = None
            db.commit()
            EVENTS_DEAD_LETTERED.inc()
            return None

        token = str(uuid4())
        event.processing_status = EVENT_PROCESSING
        event.processing_attempts += 1
        event.processing_attempts_total += 1
        event.processing_token = token
        event.processing_started_at = now
        event.processing_lease_until = now + timedelta(
            seconds=EVENT_PROCESSING_LEASE_SECONDS
        )
        event.next_retry_at = None
        db.commit()
        return token
    except Exception:
        db.rollback()
        raise
    finally:
        db.close()


def _record_expired_event_claim(
    db, event: Event, now: datetime
) -> tuple[bool, bool]:
    error = "Processing lease expired before completion"
    event.processing_token = None
    event.processing_started_at = None
    event.processing_lease_until = None
    event.last_processing_error = error

    if event.processing_attempts >= EVENT_MAX_ATTEMPTS:
        event.processing_status = EVENT_DEAD_LETTER
        return True, False

    event.processing_status = EVENT_FAILED
    event.next_retry_at = now + timedelta(
        seconds=retry_delay_seconds(
            event.processing_attempts,
            EVENT_RETRY_BASE_SECONDS,
            EVENT_RETRY_MAX_SECONDS,
        )
    )
    _add_outbox_message(
        db,
        event.id,
        PROCESS_EVENT,
        f"event:{event.id}:process:{event.processing_attempts}",
        available_at=event.next_retry_at,
    )
    return False, True


def _record_event_failure(event_id: int, token: str, error: Exception) -> None:
    db = SessionLocal()
    now = datetime.now(timezone.utc)
    try:
        event = (
            db.query(Event)
            .filter(Event.id == event_id)
            .with_for_update()
            .first()
        )
        if (
            event is None
            or event.processing_status != EVENT_PROCESSING
            or event.processing_token != token
        ):
            db.rollback()
            return

        event.last_processing_error = safe_error_message(error)
        event.processing_token = None
        event.processing_started_at = None
        event.processing_lease_until = None
        if (
            not is_retryable_error(error)
            or event.processing_attempts >= EVENT_MAX_ATTEMPTS
        ):
            event.processing_status = EVENT_DEAD_LETTER
            event.next_retry_at = None
            dead_lettered = True
            retry_scheduled = False
        else:
            event.processing_status = EVENT_FAILED
            dead_lettered = False
            retry_scheduled = True
            event.next_retry_at = now + timedelta(
                seconds=retry_delay_seconds(
                    event.processing_attempts,
                    EVENT_RETRY_BASE_SECONDS,
                    EVENT_RETRY_MAX_SECONDS,
                )
            )
            _add_outbox_message(
                db,
                event.id,
                PROCESS_EVENT,
                f"event:{event.id}:process:{event.processing_attempts}",
                available_at=event.next_retry_at,
            )
        db.commit()
        EVENTS_FAILED.inc()
        if retry_scheduled:
            RETRY_ATTEMPTS.labels(pipeline="event").inc()
        if dead_lettered:
            EVENTS_DEAD_LETTERED.inc()
    except Exception:
        db.rollback()
        raise
    finally:
        db.close()


@celery_app.task(name="app.tasks.process_event")
def process_event(event_id: int, queued_at: float | None = None):
    processing_start = time.perf_counter()
    token = _claim_event_for_processing(event_id)
    if token is None:
        return False

    db = SessionLocal()
    try:
        event = (
            db.query(Event)
            .filter(Event.id == event_id)
            .with_for_update()
            .first()
        )
        if (
            event is None
            or event.processing_status != EVENT_PROCESSING
            or event.processing_token != token
        ):
            db.rollback()
            return False

        created_alerts = run_all_rules(db=db, event=event, commit=False)
        db.flush()
        event.processing_status = EVENT_PROCESSED
        event.processed_at = datetime.now(timezone.utc)
        event.processing_token = None
        event.processing_started_at = None
        event.processing_lease_until = None
        event.next_retry_at = None
        event.last_processing_error = None

        _add_outbox_message(
            db, event.id, INDEX_EVENT, f"event:{event.id}:index"
        )
        for alert in created_alerts:
            _add_outbox_message(
                db,
                event.id,
                PUBLISH_ALERT,
                f"event:{event.id}:alert:{alert.id}:publish",
                alert_id=alert.id,
            )
        db.commit()
    except Exception as exc:
        db.rollback()
        logger.error(
            "Event processing failed event_id=%s error=%s",
            event_id,
            safe_error_message(exc),
        )
        _record_event_failure(event_id, token, exc)
        return False
    finally:
        db.close()

    elapsed_ms = (time.perf_counter() - processing_start) * 1000
    EVENTS_PROCESSED.inc()
    EVENT_PROCESSING_DURATION.observe(elapsed_ms / 1000)
    queued_ms = (
        (time.time() - queued_at) * 1000 if queued_at is not None else None
    )
    logger.info(
        "Event processed event_id=%s processing_ms=%.3f queue_ms=%s",
        event_id,
        elapsed_ms,
        f"{queued_ms:.3f}" if queued_ms is not None else "unknown",
    )
    return True


async def _publish_event_payload(payload: dict) -> None:
    redis = None
    try:
        redis = get_redis(socket_timeout=OUTBOX_NETWORK_TIMEOUT_SECONDS)
        await asyncio.wait_for(
            redis.publish(
                user_event_channel(payload["user_id"]),
                json.dumps(payload),
            ),
            timeout=OUTBOX_NETWORK_TIMEOUT_SECONDS,
        )
    except Exception:
        REDIS_PUBLICATION_FAILURES.inc()
        raise
    finally:
        if redis is not None:
            await redis.aclose()


async def _publish_alert_payload(user_id: int, payload: dict) -> None:
    redis = None
    try:
        redis = get_redis(socket_timeout=OUTBOX_NETWORK_TIMEOUT_SECONDS)
        await asyncio.wait_for(
            redis.publish(
                user_alert_channel(user_id),
                json.dumps(payload),
            ),
            timeout=OUTBOX_NETWORK_TIMEOUT_SECONDS,
        )
    except Exception:
        REDIS_PUBLICATION_FAILURES.inc()
        raise
    finally:
        if redis is not None:
            await redis.aclose()


async def publish_alert(alert: Alert):
    if alert.user_id is None:
        return
    await _publish_alert_payload(alert.user_id, _alert_payload(alert))


def _claim_outbox_batch(limit: int) -> list[dict]:
    db = SessionLocal()
    now = datetime.now(timezone.utc)
    claims = []
    try:
        messages = (
            db.query(OutboxMessage)
            .filter(
                OutboxMessage.status == OUTBOX_PENDING,
                OutboxMessage.available_at <= now,
            )
            .order_by(OutboxMessage.id)
            .with_for_update(skip_locked=True)
            .limit(limit)
            .all()
        )
        for message in messages:
            token = str(uuid4())
            message.status = OUTBOX_PROCESSING
            message.attempt_count += 1
            message.lease_until = now + timedelta(seconds=OUTBOX_LEASE_SECONDS)
            message.claim_token = token
            claims.append(
                {
                    "id": message.id,
                    "event_id": message.event_id,
                    "alert_id": message.alert_id,
                    "authentication_attempt_id": (
                        message.authentication_attempt_id
                    ),
                    "kind": message.kind,
                    "attempt_count": message.attempt_count,
                    "claim_token": token,
                }
            )
        db.commit()
        return claims
    except Exception:
        db.rollback()
        raise
    finally:
        db.close()


def _load_event_payload(event_id: int) -> dict:
    db = SessionLocal()
    try:
        event = db.query(Event).filter(Event.id == event_id).first()
        if event is None:
            raise LookupError(f"Event {event_id} no longer exists")
        return _event_payload(event)
    finally:
        db.close()


def _load_alert(alert_id: int) -> tuple[int | None, dict]:
    db = SessionLocal()
    try:
        alert = db.query(Alert).filter(Alert.id == alert_id).first()
        if alert is None:
            raise LookupError(f"Alert {alert_id} is unavailable for publication")
        return alert.user_id, _alert_payload(alert)
    finally:
        db.close()


def _load_admin_user_ids() -> list[int]:
    db = SessionLocal()
    try:
        return [
            user_id
            for (user_id,) in db.query(User.id)
            .filter(User.is_admin.is_(True))
            .order_by(User.id)
            .all()
        ]
    finally:
        db.close()


def _process_authentication_attempt(attempt_id: int) -> None:
    from app.detection.rules import check_authentication_attempt

    db = SessionLocal()
    try:
        attempt = (
            db.query(AuthenticationAttempt)
            .filter(AuthenticationAttempt.id == attempt_id)
            .first()
        )
        if attempt is None:
            raise LookupError(
                f"Authentication attempt {attempt_id} no longer exists"
            )

        alert = check_authentication_attempt(db, attempt, commit=False)
        if alert is not None:
            db.flush()
            db.add(
                OutboxMessage(
                    alert_id=alert.id,
                    kind=PUBLISH_ALERT,
                    dedupe_key=(
                        f"authentication-attempt:{attempt.id}:"
                        f"alert:{alert.id}:publish"
                    ),
                )
            )
        db.commit()
    except Exception:
        db.rollback()
        raise
    finally:
        db.close()


def _renew_outbox_lease(claim: dict) -> bool:
    db = SessionLocal()
    now = datetime.now(timezone.utc)
    try:
        message = (
            db.query(OutboxMessage)
            .filter(
                OutboxMessage.id == claim["id"],
                OutboxMessage.status == OUTBOX_PROCESSING,
                OutboxMessage.claim_token == claim["claim_token"],
                OutboxMessage.lease_until > now,
            )
            .with_for_update()
            .first()
        )
        if message is None:
            db.rollback()
            return False
        message.lease_until = now + timedelta(seconds=OUTBOX_LEASE_SECONDS)
        db.commit()
        return True
    except Exception:
        db.rollback()
        raise
    finally:
        db.close()


def _dispatch_outbox_claim(claim: dict) -> bool:
    kind = claim["kind"]
    event_id = claim["event_id"]
    if kind == PROCESS_EVENT:
        payload = None
    elif kind == PROCESS_AUTH_ATTEMPT:
        payload = None
    elif kind == INDEX_EVENT:
        payload = _load_event_payload(event_id)
    elif kind == PUBLISH_EVENT:
        payload = _load_event_payload(event_id)
    elif kind == PUBLISH_ALERT:
        user_id, payload = _load_alert(claim["alert_id"])
    else:
        raise ValueError(f"Unsupported outbox kind: {kind}")

    if not _renew_outbox_lease(claim):
        return False

    if kind == PROCESS_EVENT:
        process_event.apply_async(args=[event_id], retry=False)
    elif kind == PROCESS_AUTH_ATTEMPT:
        _process_authentication_attempt(claim["authentication_attempt_id"])
    elif kind == INDEX_EVENT:
        try:
            index_event(event_id=event_id, event_data=payload)
        except Exception:
            ELASTICSEARCH_INDEX_FAILURES.inc()
            raise
    elif kind == PUBLISH_EVENT:
        asyncio.run(_publish_event_payload(payload))
    else:
        if user_id is None:
            for admin_user_id in _load_admin_user_ids():
                asyncio.run(_publish_alert_payload(admin_user_id, payload))
        else:
            asyncio.run(_publish_alert_payload(user_id, payload))
    return True


def _mark_outbox_dispatched(claim: dict) -> bool:
    db = SessionLocal()
    try:
        message = (
            db.query(OutboxMessage)
            .filter(
                OutboxMessage.id == claim["id"],
                OutboxMessage.status == OUTBOX_PROCESSING,
                OutboxMessage.claim_token == claim["claim_token"],
            )
            .with_for_update()
            .first()
        )
        marked = message is not None
        if marked:
            message.status = OUTBOX_DISPATCHED
            message.dispatched_at = datetime.now(timezone.utc)
            message.lease_until = None
            message.claim_token = None
            message.last_error = None
        db.commit()
        return marked
    except Exception:
        db.rollback()
        raise
    finally:
        db.close()


def _mark_outbox_failed(claim: dict, error: Exception) -> None:
    db = SessionLocal()
    now = datetime.now(timezone.utc)
    try:
        message = (
            db.query(OutboxMessage)
            .filter(
                OutboxMessage.id == claim["id"],
                OutboxMessage.status == OUTBOX_PROCESSING,
                OutboxMessage.claim_token == claim["claim_token"],
            )
            .with_for_update()
            .first()
        )
        if message is None:
            db.rollback()
            return

        message_kind = message.kind
        message.last_error = safe_error_message(error)
        message.lease_until = None
        message.claim_token = None
        retry_scheduled = False
        outbox_dead_lettered = False
        event_dead_lettered = False
        if (
            not is_retryable_error(error)
            or message.attempt_count >= OUTBOX_MAX_ATTEMPTS
        ):
            message.status = OUTBOX_DEAD_LETTER
            outbox_dead_lettered = True
            if message.kind == PROCESS_EVENT:
                event = (
                    db.query(Event)
                    .filter(Event.id == message.event_id)
                    .with_for_update()
                    .first()
                )
                if event is not None and event.processing_status in (
                    EVENT_PENDING,
                    EVENT_FAILED,
                ):
                    event.processing_status = EVENT_DEAD_LETTER
                    event.next_retry_at = None
                    event.last_processing_error = message.last_error
                    event_dead_lettered = True
        else:
            message.status = OUTBOX_PENDING
            retry_scheduled = True
            message.available_at = now + timedelta(
                seconds=retry_delay_seconds(
                    message.attempt_count,
                    OUTBOX_RETRY_BASE_SECONDS,
                    OUTBOX_RETRY_MAX_SECONDS,
                )
            )
        db.commit()
        OUTBOX_DISPATCH_FAILURES.inc()
        if retry_scheduled:
            RETRY_ATTEMPTS.labels(pipeline="outbox").inc()
        if outbox_dead_lettered:
            OUTBOX_DEAD_LETTERED_METRIC.inc()
        if event_dead_lettered:
            EVENTS_DEAD_LETTERED.inc()
    except Exception:
        db.rollback()
        raise
    finally:
        db.close()


def _dispatch_and_record_claim(claim: dict) -> bool:
    dispatch_started = time.perf_counter()
    try:
        if not _dispatch_outbox_claim(claim):
            return False
        if not _mark_outbox_dispatched(claim):
            return False
        OUTBOX_DISPATCHED_METRIC.inc()
        OUTBOX_DISPATCH_DURATION.observe(
            time.perf_counter() - dispatch_started
        )
        return True
    except Exception as exc:
        logger.error(
            "Outbox dispatch failed message_id=%s kind=%s error=%s",
            claim["id"],
            claim["kind"],
            safe_error_message(exc),
        )
        _mark_outbox_failed(claim, exc)
        return False


@celery_app.task(name="app.tasks.dispatch_outbox")
def dispatch_outbox(limit: int = OUTBOX_BATCH_SIZE) -> int:
    if limit <= 0:
        return 0

    dispatched = 0
    remaining = limit
    while remaining:
        claims = _claim_outbox_batch(
            min(remaining, OUTBOX_DISPATCH_CONCURRENCY)
        )
        if not claims:
            break
        remaining -= len(claims)
        if len(claims) == 1:
            dispatched += int(_dispatch_and_record_claim(claims[0]))
            continue
        with ThreadPoolExecutor(max_workers=len(claims)) as executor:
            futures = [
                executor.submit(_dispatch_and_record_claim, claim)
                for claim in claims
            ]
            for future in as_completed(futures):
                dispatched += int(future.result())
    return dispatched


def _recover_stale_outbox(now: datetime) -> int:
    db = SessionLocal()
    recovered = 0
    retried = 0
    dead_lettered = 0
    event_dead_lettered = 0
    try:
        messages = (
            db.query(OutboxMessage)
            .filter(
                OutboxMessage.status == OUTBOX_PROCESSING,
                OutboxMessage.lease_until <= now,
            )
            .order_by(OutboxMessage.id)
            .with_for_update(skip_locked=True)
            .limit(RECOVERY_BATCH_SIZE)
            .all()
        )
        for message in messages:
            recovered += 1
            message.last_error = "Dispatch lease expired before completion"
            message.lease_until = None
            message.claim_token = None
            if message.attempt_count >= OUTBOX_MAX_ATTEMPTS:
                message.status = OUTBOX_DEAD_LETTER
                dead_lettered += 1
                if message.kind == PROCESS_EVENT:
                    event = (
                        db.query(Event)
                        .filter(Event.id == message.event_id)
                        .with_for_update()
                        .first()
                    )
                    if event is not None and event.processing_status in (
                        EVENT_PENDING,
                        EVENT_FAILED,
                    ):
                        event.processing_status = EVENT_DEAD_LETTER
                        event.next_retry_at = None
                        event.last_processing_error = message.last_error
                        event_dead_lettered += 1
            else:
                message.status = OUTBOX_PENDING
                retried += 1
                message.available_at = now + timedelta(
                    seconds=retry_delay_seconds(
                        message.attempt_count,
                        OUTBOX_RETRY_BASE_SECONDS,
                        OUTBOX_RETRY_MAX_SECONDS,
                    )
                )
        db.commit()
        RECOVERY_OPERATIONS.labels(resource="outbox").inc(recovered)
        OUTBOX_DISPATCH_FAILURES.inc(recovered)
        RETRY_ATTEMPTS.labels(pipeline="outbox").inc(retried)
        OUTBOX_DEAD_LETTERED_METRIC.inc(dead_lettered)
        EVENTS_DEAD_LETTERED.inc(event_dead_lettered)
        return recovered
    except Exception:
        db.rollback()
        raise
    finally:
        db.close()


def _recover_stale_events(now: datetime) -> int:
    db = SessionLocal()
    recovered = 0
    retried = 0
    dead_lettered = 0
    try:
        events = (
            db.query(Event)
            .filter(
                Event.processing_status == EVENT_PROCESSING,
                Event.processing_lease_until <= now,
            )
            .order_by(Event.id)
            .with_for_update(skip_locked=True)
            .limit(RECOVERY_BATCH_SIZE)
            .all()
        )
        for event in events:
            was_dead_lettered, was_retried = _record_expired_event_claim(
                db, event, now
            )
            recovered += 1
            dead_lettered += int(was_dead_lettered)
            retried += int(was_retried)
        db.commit()
        RECOVERY_OPERATIONS.labels(resource="event").inc(recovered)
        EVENTS_FAILED.inc(recovered)
        RETRY_ATTEMPTS.labels(pipeline="event").inc(retried)
        EVENTS_DEAD_LETTERED.inc(dead_lettered)
        return recovered
    except Exception:
        db.rollback()
        raise
    finally:
        db.close()


@celery_app.task(name="app.tasks.recover_pipeline_state")
def recover_pipeline_state() -> dict[str, int]:
    now = datetime.now(timezone.utc)
    return {
        "outbox": _recover_stale_outbox(now),
        "events": _recover_stale_events(now),
    }


@celery_app.task(name="app.tasks.reconcile_stranded_process_events")
def reconcile_stranded_process_events() -> dict[str, int]:
    db = SessionLocal()
    examined = 0
    recovered = 0
    dead_lettered = 0
    now = datetime.now(timezone.utc)
    grace_cutoff = now - timedelta(
        seconds=PROCESS_EVENT_RECONCILIATION_GRACE_SECONDS
    )
    qualifying_dispatched_message = exists().where(
        OutboxMessage.event_id == Event.id,
        OutboxMessage.kind == PROCESS_EVENT,
        OutboxMessage.status == OUTBOX_DISPATCHED,
        OutboxMessage.dispatched_at <= grace_cutoff,
    )

    try:
        events = (
            db.query(Event)
            .filter(
                Event.processing_status == EVENT_PENDING,
                Event.processing_token.is_(None),
                Event.processing_started_at.is_(None),
                Event.processing_lease_until.is_(None),
                or_(
                    Event.next_retry_at.is_(None),
                    Event.next_retry_at <= now,
                ),
                qualifying_dispatched_message,
            )
            .order_by(Event.id)
            .with_for_update(skip_locked=True)
            .limit(RECOVERY_BATCH_SIZE)
            .all()
        )
        examined = len(events)

        for event in events:
            message = (
                db.query(OutboxMessage)
                .filter(
                    OutboxMessage.event_id == event.id,
                    OutboxMessage.kind == PROCESS_EVENT,
                    OutboxMessage.status == OUTBOX_DISPATCHED,
                    OutboxMessage.dispatched_at <= grace_cutoff,
                )
                .order_by(OutboxMessage.dispatched_at.desc())
                .with_for_update()
                .first()
            )
            if message is None:
                continue

            message.lease_until = None
            message.claim_token = None
            message.last_error = (
                "PROCESS_EVENT task was not claimed before reconciliation"
            )
            if message.attempt_count >= OUTBOX_MAX_ATTEMPTS:
                message.status = OUTBOX_DEAD_LETTER
                event.processing_status = EVENT_DEAD_LETTER
                event.next_retry_at = None
                event.last_processing_error = message.last_error
                dead_lettered += 1
                continue

            message.status = OUTBOX_PENDING
            message.available_at = now
            message.dispatched_at = None
            recovered += 1

        db.commit()
    except Exception as exc:
        db.rollback()
        PROCESS_EVENT_RECONCILIATION_FAILURES.inc()
        logger.error(
            "PROCESS_EVENT reconciliation failed error=%s",
            safe_error_message(exc),
        )
        raise
    finally:
        db.close()
        PROCESS_EVENT_RECONCILIATION_EVENTS_EXAMINED.inc(examined)

    PROCESS_EVENT_RECONCILIATION_EVENTS_RECOVERED.inc(recovered)
    if recovered:
        RETRY_ATTEMPTS.labels(pipeline="outbox").inc(recovered)
    if dead_lettered:
        OUTBOX_DEAD_LETTERED_METRIC.inc(dead_lettered)
        EVENTS_DEAD_LETTERED.inc(dead_lettered)
    return {
        "examined": examined,
        "recovered": recovered,
        "dead_lettered": dead_lettered,
    }


@celery_app.task(name="app.tasks.generate_alert_summary")
def generate_alert_summary():
    db = SessionLocal()
    try:
        now = datetime.now(timezone.utc)
        recent_alerts = (
            db.query(Alert)
            .filter(
                Alert.created_at >= now - timedelta(minutes=5),
                Alert.user_id.isnot(None),
            )
            .all()
        )

        summaries: dict[int, dict] = {}
        generated_at = now.isoformat()
        for alert in recent_alerts:
            summary = summaries.setdefault(
                alert.user_id,
                {
                    "total_alerts": 0,
                    "high": 0,
                    "critical": 0,
                    "generated_at": generated_at,
                },
            )
            summary["total_alerts"] += 1
            if alert.severity == AlertSeverity.HIGH:
                summary["high"] += 1
            elif alert.severity == AlertSeverity.CRITICAL:
                summary["critical"] += 1

        for user_id, summary in summaries.items():
            asyncio.run(publish_alert_summary(user_id, summary))
        return summaries
    finally:
        db.close()


async def publish_alert_summary(user_id: int, summary: dict):
    redis = None
    try:
        redis = get_redis(socket_timeout=OUTBOX_NETWORK_TIMEOUT_SECONDS)
        await redis.publish(
            user_alert_summary_channel(user_id),
            json.dumps(summary),
        )
    except Exception:
        REDIS_PUBLICATION_FAILURES.inc()
        raise
    finally:
        if redis is not None:
            await redis.aclose()
