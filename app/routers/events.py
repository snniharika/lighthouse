from fastapi import Query
from app.es_client import search_events

from fastapi import HTTPException
from fastapi import APIRouter
from fastapi import Depends
from fastapi import Request
from fastapi import status
from app.rate_limit import limiter
import time
from sqlalchemy.orm import Session

from datetime import datetime
from app.crud.events import create_event
from app.crud.events import get_events_by_user
from app.crud.events import get_event_by_id
from app.dependencies import get_db
from app.dependencies import get_current_user
from app.schemas.schemas import EventCreate
from app.schemas.schemas import EventResponse
from app.constants import user_event_channel
from app.tasks import process_event

import json
from app.redis_client import get_redis

router = APIRouter(
    prefix="/events",
    tags=["Events"],
)

@router.post(
    "/ingest",
    response_model=EventResponse,
    status_code=status.HTTP_202_ACCEPTED,
)
@limiter.limit("100000/minute")
async def ingest_event(
    request: Request,
    event_data: EventCreate,
    db: Session = Depends(get_db),
    current_user=Depends(
        get_current_user
    ),
):
    event = create_event(
        db=db,
        source=event_data.source,
        severity=event_data.severity,
        message=event_data.message,
        user_id=current_user.id,
    )
    queued_at = time.time()
    process_event.delay(event.id,queued_at)
    redis = get_redis()

    try:
        await redis.publish(
            user_event_channel(event.user_id),
            json.dumps(
                {
                    "id": event.id,
                    "source": event.source,
                    "severity": event.severity,
                    "message": event.message,
                    "timestamp": event.timestamp.isoformat(),
                    "user_id": event.user_id,
                }
            ),
        )
    finally:
        await redis.aclose()

    return event



@router.get(
    "",
    response_model=list[EventResponse],
)
def get_my_events(
    severity: str | None = None,
    source: str | None = None,
    start_time: datetime | None = None,
    end_time: datetime | None = None,
    skip: int = 0,
    limit: int = 20,
    current_user=Depends(
        get_current_user
    ),
    db: Session = Depends(get_db),
):
    return get_events_by_user(
        db=db,
        user_id=current_user.id,
        severity=severity,
        source=source,
        start_time=start_time,
        end_time=end_time,
        skip=skip,
        limit=limit,
    )


@router.get(
    "/search",
)
def search_event_logs(
    q: str | None = Query(
        default=None,
    ),
    severity: str | None = Query(
        default=None,
    ),
    limit: int = Query(
        default=50,
        ge=1,
        le=100,
    ),
    current_user=Depends(
        get_current_user,
    ),
):
    results = search_events(
        user_id=current_user.id,
        query=q,
        severity=severity,
        limit=limit,
    )

    return {
        "count": len(results),
        "results": results,
    }   

@router.get(
    "/{event_id}",
    response_model=EventResponse,
)
def get_event(
    event_id: int,
    current_user=Depends(get_current_user),
    db: Session = Depends(get_db),
):
    event = get_event_by_id(
        db,
        event_id,
    )

    if not event:
        raise HTTPException(
            status_code=404,
            detail="Event not found",
        )

    if event.user_id != current_user.id:
        raise HTTPException(
            status_code=403,   #Logged in but forbidden (ex: when tok valid but trying to access other's events)
            detail="Access denied",
        )

    return event