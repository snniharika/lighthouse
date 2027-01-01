import asyncio
import hashlib
import logging
from uuid import uuid4

from sqlalchemy.orm import Session

from app.constants import API_ABUSE_THRESHOLD
from app.constants import API_ABUSE_WINDOW_SECONDS
from app.crud.alerts import create_alert
from app.crud.alerts import lock_unresolved_alert_key
from app.database import SessionLocal
from app.models.models import Alert
from app.models.models import AlertSeverity
from app.models.models import AlertType
from app.models.models import OutboxMessage
from app.pipeline_metrics import API_ABUSE_ALERTS_GENERATED
from app.pipeline_metrics import API_ABUSE_REQUESTS
from app.pipeline_metrics import API_ABUSE_THRESHOLD_VIOLATIONS
from app.redis_client import get_redis
from app.reliability import safe_error_message

logger = logging.getLogger(__name__)

_SLIDING_WINDOW_SCRIPT = """
local time_parts = redis.call('TIME')
local now_us = tonumber(time_parts[1]) * 1000000
    + tonumber(time_parts[2])
local window_us = tonumber(ARGV[3]) * 1000000
redis.call('ZREMRANGEBYSCORE', KEYS[1], '-inf', now_us - window_us)
redis.call('ZADD', KEYS[1], now_us, ARGV[1])
local request_count = redis.call('ZCARD', KEYS[1])
redis.call('EXPIRE', KEYS[1], tonumber(ARGV[3]) + 1)

if request_count <= tonumber(ARGV[2]) then
    redis.call('DEL', KEYS[2])
    return {request_count, 0}
end

local started = redis.call(
    'SET', KEYS[2], ARGV[1], 'NX', 'EX', tonumber(ARGV[3]) + 1
)
if started then
    return {request_count, 1}
end
redis.call('EXPIRE', KEYS[2], tonumber(ARGV[3]) + 1)
return {request_count, 0}
"""

_RELEASE_EPISODE_SCRIPT = """
if redis.call('GET', KEYS[1]) == ARGV[1] then
    return redis.call('DEL', KEYS[1])
end
return 0
"""


def _persist_api_abuse_alert(
    user_id: int,
    credential_id: str,
    request_count: int,
) -> bool:
    db: Session = SessionLocal()
    source_identifier = f"api-key:{credential_id}"
    try:
        lock_unresolved_alert_key(
            db,
            user_id,
            AlertType.API_ABUSE,
            source_identifier,
        )
        existing_alert = (
            db.query(Alert)
            .filter(
                Alert.user_id == user_id,
                Alert.alert_type == AlertType.API_ABUSE,
                Alert.source_identifier == source_identifier,
                Alert.resolved.is_(False),
            )
            .first()
        )
        if existing_alert is not None:
            db.commit()
            return False

        alert = create_alert(
            db=db,
            user_id=user_id,
            alert_type=AlertType.API_ABUSE,
            severity=AlertSeverity.HIGH,
            source_identifier=source_identifier,
            description=(
                f"Detected {request_count} requests from an API credential "
                f"within {API_ABUSE_WINDOW_SECONDS} seconds"
            ),
            commit=False,
        )
        db.add(
            OutboxMessage(
                event_id=None,
                alert_id=alert.id,
                kind="PUBLISH_ALERT",
                dedupe_key=(
                    f"api-abuse:{credential_id}:alert:{alert.id}:publish"
                ),
            )
        )
        db.commit()
        return True
    except Exception:
        db.rollback()
        raise
    finally:
        db.close()


async def observe_api_key_request(
    user_id: int,
    credential_id: str,
) -> None:
    API_ABUSE_REQUESTS.inc()

    credential_scope = hashlib.sha256(
        credential_id.encode("utf-8")
    ).hexdigest()
    redis_hash_tag = "{" + credential_scope + "}"
    request_key = f"lighthouse:api-abuse:{redis_hash_tag}:requests"
    episode_key = f"lighthouse:api-abuse:{redis_hash_tag}:episode"
    request_id = uuid4().hex
    redis = None
    try:
        redis = get_redis(socket_timeout=0.5)
        result = await redis.eval(
            _SLIDING_WINDOW_SCRIPT,
            2,
            request_key,
            episode_key,
            request_id,
            API_ABUSE_THRESHOLD,
            API_ABUSE_WINDOW_SECONDS,
        )
        request_count, new_episode = int(result[0]), bool(int(result[1]))
        if not new_episode:
            return

        API_ABUSE_THRESHOLD_VIOLATIONS.inc()
        try:
            created = await asyncio.to_thread(
                _persist_api_abuse_alert,
                user_id,
                credential_id,
                request_count,
            )
        except Exception as exc:
            logger.error(
                "API abuse alert persistence failed error=%s",
                safe_error_message(exc),
            )
            try:
                await redis.eval(
                    _RELEASE_EPISODE_SCRIPT,
                    1,
                    episode_key,
                    request_id,
                )
            except Exception as release_exc:
                logger.warning(
                    "Could not release API abuse episode after persistence "
                    "failure error=%s",
                    safe_error_message(release_exc),
                )
            return
        if created:
            API_ABUSE_ALERTS_GENERATED.inc()
    except Exception as exc:
        logger.warning(
            "API abuse request tracking unavailable error=%s",
            safe_error_message(exc),
        )
    finally:
        if redis is not None:
            try:
                await redis.aclose()
            except Exception as exc:
                logger.warning(
                    "Could not close API abuse Redis connection error=%s",
                    safe_error_message(exc),
                )
