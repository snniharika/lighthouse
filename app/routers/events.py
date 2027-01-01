from fastapi import Query
from app.es_client import search_events

from fastapi import HTTPException
from fastapi import APIRouter
from fastapi import Depends
from fastapi import Request
from fastapi import status
from app.rate_limit import EVENT_INGEST_RATE_LIMIT_PER_MINUTE
from app.rate_limit import limiter
from sqlalchemy.orm import Session

from datetime import datetime
from app.crud.events import create_event
from app.crud.events import create_events
from app.crud.events import get_events_by_user
from app.crud.events import get_event_by_id
from app.dependencies import get_db
from app.dependencies import get_current_user
from app.dependencies import get_event_ingestion_user
from app.schemas.schemas import EventCreate
from app.schemas.schemas import EventBatch
from app.schemas.schemas import EventResponse
from app.pipeline_metrics import EVENTS_ACCEPTED

router = APIRouter(
    prefix="/events",
    tags=["Events"],
)

@router.post(
    "/ingest",
    response_model=EventResponse | list[EventResponse],
    status_code=status.HTTP_202_ACCEPTED,
)
@limiter.limit(f"{EVENT_INGEST_RATE_LIMIT_PER_MINUTE}/minute")
async def ingest_event(
    request: Request,
    event_data: EventCreate | EventBatch,
    db: Session = Depends(get_db),
    current_user=Depends(get_event_ingestion_user),
):
    is_batch = isinstance(event_data, list)
    if not is_batch:
        event = create_event(
            db=db,
            source=event_data.source,
            severity=event_data.severity,
            message=event_data.message,
            user_id=current_user.id,
            timestamp=getattr(event_data, "timestamp", None),
            metadata=getattr(event_data, "metadata", None),
            idempotency_key=getattr(event_data, "idempotency_key", None),
        )
        EVENTS_ACCEPTED.inc()
        return event

    events = create_events(
        db=db,
        events=[event.model_dump() for event in event_data],
        user_id=current_user.id,
    )
    EVENTS_ACCEPTED.inc(len(events))
    return events



@router.get(
    "",
    response_model=list[EventResponse],
)
def get_my_events(
    severity: str | None = None,
    source: str | None = None,
    start_time: datetime | None = None,
    end_time: datetime | None = None,
    skip: int = Query(default=0, ge=0),
    limit: int = Query(default=20, ge=1, le=100),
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
        user_id=current_user.id,
    )

    if not event:
        raise HTTPException(
            status_code=404,
            detail="Event not found",
        )

    return event
