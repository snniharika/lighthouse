from fastapi import APIRouter
from fastapi import Depends
from sqlalchemy.orm import Session

from app.crud.events import create_event
from app.crud.events import get_events_by_user
from app.dependencies import get_db
from app.dependencies import get_current_user
from app.schemas.schemas import EventCreate
from app.schemas.schemas import EventResponse

from typing import List

router = APIRouter(
    prefix="/events",
    tags=["Events"],
)

@router.post(
    "/ingest",
    response_model=EventResponse,
    status_code=201,
)
def ingest_event(
    event_data: EventCreate,
    db: Session = Depends(get_db),
    current_user = Depends(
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

    return event


@router.get(
    "", # since router already has prefix= "/events"
    response_model=List[EventResponse],
)
def get_my_events(
    current_user=Depends(get_current_user),
    db: Session = Depends(get_db),
):
    return get_events_by_user(
        db,
        current_user.id,
    )