import os

from slowapi import Limiter
from slowapi.util import get_remote_address


def _positive_int(name: str, default: int) -> int:
    value = os.getenv(name)
    if value is None:
        return default
    if not value.isascii() or not value.isdigit() or int(value) <= 0:
        raise ValueError(f"{name} must be a positive integer")
    return int(value)


EVENT_INGEST_RATE_LIMIT_PER_MINUTE = _positive_int(
    "EVENT_INGEST_RATE_LIMIT_PER_MINUTE",
    120,
)

limiter = Limiter(
    key_func=get_remote_address
)
