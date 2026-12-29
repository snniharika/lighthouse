import asyncio
import logging

from fastapi import APIRouter
from fastapi import Depends
from fastapi import HTTPException
from sqlalchemy import text
from sqlalchemy.orm import Session

from app.dependencies import get_db
from app.es_client import es_client
from app.redis_client import get_redis

logger = logging.getLogger(__name__)

router = APIRouter(
    prefix="/health",
    tags=["Health"],
)


@router.get("/ready")
def readiness(db: Session = Depends(get_db)):
    dependencies = {}
    try:
        db.execute(text("SELECT 1"))
        dependencies["postgresql"] = "healthy"
    except Exception:
        logger.warning("Readiness check failed for PostgreSQL")
        dependencies["postgresql"] = "unavailable"

    async def check_redis():
        client = get_redis(socket_timeout=1)
        try:
            await asyncio.wait_for(client.ping(), timeout=1)
        finally:
            await client.aclose()

    try:
        asyncio.run(check_redis())
        dependencies["redis"] = "healthy"
    except Exception:
        logger.warning("Readiness check failed for Redis")
        dependencies["redis"] = "unavailable"

    try:
        dependencies["elasticsearch"] = (
            "healthy" if es_client.ping() else "unavailable"
        )
    except Exception:
        logger.warning("Readiness check failed for Elasticsearch")
        dependencies["elasticsearch"] = "unavailable"

    if "unavailable" in dependencies.values():
        raise HTTPException(
            status_code=503,
            detail={"status": "not_ready", "dependencies": dependencies},
        )
    return {"status": "ready", "dependencies": dependencies}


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