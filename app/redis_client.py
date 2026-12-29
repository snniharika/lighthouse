from dotenv import load_dotenv

import os
import redis.asyncio as redis


load_dotenv()

REDIS_URL = os.getenv(
    "REDIS_URL"
)

if REDIS_URL is None:
    raise ValueError(
        "REDIS_URL is not set"
    )


def get_redis(socket_timeout: float | None = None):
    return redis.from_url(
        REDIS_URL,
        decode_responses=True,
        socket_timeout=socket_timeout,
    )