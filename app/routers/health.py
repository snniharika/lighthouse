from fastapi import APIRouter
from app.redis_client import get_redis

router = APIRouter(
    prefix="/health",
    tags=["Health"],
)


@router.get("/redis")
async def redis_health():

    redis = get_redis()

    try:

        await redis.ping()

        return {
            "status": "healthy",
            "service": "redis",
        }

    finally:

        await redis.aclose()