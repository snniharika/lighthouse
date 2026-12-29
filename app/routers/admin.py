from fastapi import APIRouter
from fastapi import Depends
from fastapi import HTTPException
from fastapi import Query
from fastapi import status
from sqlalchemy.orm import Session

from app.crud.dead_letters import list_dead_letters
from app.crud.dead_letters import redrive_dead_letter_event
from app.crud.dead_letters import redrive_dead_letter_outbox
from app.dependencies import get_current_admin
from app.dependencies import get_db


router = APIRouter(
    prefix="/admin/dead-letters",
    tags=["Administrator operations"],
    dependencies=[Depends(get_current_admin)],
)


@router.get("")
def inspect_dead_letters(
    limit: int = Query(default=100, ge=1, le=500),
    _admin=Depends(get_current_admin),
    db: Session = Depends(get_db),
):
    return list_dead_letters(db, limit)


@router.post(
    "/events/{event_id}/redrive",
    status_code=status.HTTP_202_ACCEPTED,
)
def redrive_event(
    event_id: int,
    admin=Depends(get_current_admin),
    db: Session = Depends(get_db),
):
    try:
        event = redrive_dead_letter_event(
            db,
            event_id,
            actor_user_id=admin.id,
            actor_username=admin.username,
        )
    except LookupError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc
    except ValueError as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from exc
    return {
        "event_id": event.id,
        "status": event.processing_status,
        "attempts": event.processing_attempts_total,
    }


@router.post(
    "/outbox/{outbox_id}/redrive",
    status_code=status.HTTP_202_ACCEPTED,
)
def redrive_outbox(
    outbox_id: int,
    admin=Depends(get_current_admin),
    db: Session = Depends(get_db),
):
    try:
        message = redrive_dead_letter_outbox(
            db,
            outbox_id,
            actor_user_id=admin.id,
            actor_username=admin.username,
        )
    except LookupError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc
    except ValueError as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from exc
    return {
        "outbox_id": message.id,
        "event_id": message.event_id,
        "kind": message.kind,
        "status": message.status,
    }
