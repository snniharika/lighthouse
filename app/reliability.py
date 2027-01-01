import os
import re


def _positive_int(name: str, default: int) -> int:
    value = os.getenv(name, str(default))
    try:
        parsed = int(value)
    except ValueError as exc:
        raise ValueError(f"{name} must be a positive integer") from exc
    if parsed <= 0:
        raise ValueError(f"{name} must be a positive integer")
    return parsed


EVENT_MAX_ATTEMPTS = _positive_int("EVENT_MAX_ATTEMPTS", 5)
EVENT_RETRY_BASE_SECONDS = _positive_int("EVENT_RETRY_BASE_SECONDS", 5)
EVENT_RETRY_MAX_SECONDS = _positive_int("EVENT_RETRY_MAX_SECONDS", 300)
EVENT_PROCESSING_LEASE_SECONDS = _positive_int(
    "EVENT_PROCESSING_LEASE_SECONDS", 300
)
OUTBOX_MAX_ATTEMPTS = _positive_int("OUTBOX_MAX_ATTEMPTS", 10)
OUTBOX_RETRY_BASE_SECONDS = _positive_int("OUTBOX_RETRY_BASE_SECONDS", 5)
OUTBOX_RETRY_MAX_SECONDS = _positive_int("OUTBOX_RETRY_MAX_SECONDS", 300)
OUTBOX_LEASE_SECONDS = _positive_int("OUTBOX_LEASE_SECONDS", 120)
OUTBOX_NETWORK_TIMEOUT_SECONDS = _positive_int(
    "OUTBOX_NETWORK_TIMEOUT_SECONDS", 30
)
OUTBOX_BATCH_SIZE = _positive_int("OUTBOX_BATCH_SIZE", 100)
OUTBOX_DISPATCH_CONCURRENCY = _positive_int(
    "OUTBOX_DISPATCH_CONCURRENCY", 8
)
RECOVERY_BATCH_SIZE = _positive_int("RECOVERY_BATCH_SIZE", 100)
PROCESS_EVENT_RECONCILIATION_GRACE_SECONDS = _positive_int(
    "PROCESS_EVENT_RECONCILIATION_GRACE_SECONDS",
    600,
)

if OUTBOX_LEASE_SECONDS <= OUTBOX_NETWORK_TIMEOUT_SECONDS:
    raise ValueError(
        "OUTBOX_LEASE_SECONDS must exceed OUTBOX_NETWORK_TIMEOUT_SECONDS"
    )

EVENT_PENDING = "PENDING"
EVENT_PROCESSING = "PROCESSING"
EVENT_PROCESSED = "PROCESSED"
EVENT_FAILED = "FAILED"
EVENT_DEAD_LETTER = "DEAD_LETTER"

OUTBOX_PENDING = "PENDING"
OUTBOX_PROCESSING = "PROCESSING"
OUTBOX_DISPATCHED = "DISPATCHED"
OUTBOX_DEAD_LETTER = "DEAD_LETTER"

PROCESS_EVENT = "PROCESS_EVENT"
PROCESS_AUTH_ATTEMPT = "PROCESS_AUTH_ATTEMPT"
INDEX_EVENT = "INDEX_EVENT"
PUBLISH_EVENT = "PUBLISH_EVENT"
PUBLISH_ALERT = "PUBLISH_ALERT"


def retry_delay_seconds(attempt: int, base: int, maximum: int) -> int:
    if attempt <= 0:
        raise ValueError("attempt must be a positive integer")
    return min(base * (2 ** (attempt - 1)), maximum)


def safe_error_message(error: Exception, limit: int = 1000) -> str:
    message = str(error)
    message = re.sub(
        r"(?i)\b(authorization|password|token|secret|api[_-]?key)\b"
        r"(\s*[:=]\s*|\s+)[^\s,;]+",
        r"\1=[REDACTED]",
        message,
    )
    message = re.sub(
        r"(?i)\b(bearer)\s+[A-Za-z0-9._~+/-]+=*",
        r"\1 [REDACTED]",
        message,
    )
    message = re.sub(
        r"(?i)\b((?:postgres(?:ql)?|redis)(?:\+[A-Za-z0-9_.-]+)?://)"
        r"[^/@\s]+@",
        r"\1[REDACTED]@",
        message,
    )
    message = re.sub(
        r"\beyJ[A-Za-z0-9_-]*\.[A-Za-z0-9_-]+\.[A-Za-z0-9_-]+\b",
        "[REDACTED]",
        message,
    )
    return f"{type(error).__name__}: {message}"[:limit]


def is_retryable_error(error: Exception) -> bool:
    from elastic_transport import ApiError
    from elastic_transport import TransportError
    from kombu.exceptions import OperationalError as BrokerOperationalError
    from redis.exceptions import ConnectionError as RedisConnectionError
    from redis.exceptions import TimeoutError as RedisTimeoutError
    from sqlalchemy.exc import DBAPIError
    from sqlalchemy.exc import InterfaceError
    from sqlalchemy.exc import IntegrityError
    from sqlalchemy.exc import OperationalError

    if isinstance(error, IntegrityError):
        return False
    if isinstance(error, ApiError):
        status = getattr(getattr(error, "meta", None), "status", None)
        return status == 429 or (isinstance(status, int) and status >= 500)
    if isinstance(error, DBAPIError):
        return error.connection_invalidated or isinstance(
            error, (InterfaceError, OperationalError)
        )
    return isinstance(
        error,
        (
            TimeoutError,
            ConnectionError,
            OSError,
            RedisConnectionError,
            RedisTimeoutError,
            BrokerOperationalError,
            TransportError,
        ),
    )
