from fastapi import HTTPException
from fastapi import APIRouter
from fastapi import Depends
from fastapi import Request
from app.rate_limit import limiter

from sqlalchemy.orm import Session

from datetime import datetime
from app.crud.events import create_event
from app.crud.events import get_events_by_user
from app.crud.events import get_event_by_id
from app.dependencies import get_db
from app.dependencies import get_current_user
from app.schemas.schemas import EventCreate
from app.schemas.schemas import EventResponse
from app.constants import EVENT_CHANNEL
from app.constants import ALERT_CHANNEL
from app.detection.rules import run_all_rules
from app.models.models import Alert
from typing import List

import json
from app.redis_client import get_redis

router = APIRouter(
    prefix="/events",
    tags=["Events"],
)

@router.post(
    "/ingest",
    response_model=EventResponse,
    status_code=201,
)
@limiter.limit("30/minute")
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

    redis = get_redis()

    run_all_rules(
        db=db,
        event=event,
    )

    latest_alert = (
        db.query(Alert)
        .order_by(Alert.id.desc())
        .first()
    )

    if latest_alert:
        await redis.publish(
            ALERT_CHANNEL,
            json.dumps(
                {
                    "id": latest_alert.id,
                    "alert_type": latest_alert.alert_type.value,
                    "severity": latest_alert.severity.value,
                    "source_identifier": latest_alert.source_identifier,
                    "description": latest_alert.description,
                    "created_at": latest_alert.created_at.isoformat(),
                    "resolved": latest_alert.resolved,
                }
            ),
        )

    await redis.publish(
        EVENT_CHANNEL,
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