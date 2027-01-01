from datetime import date
from typing import Literal

from fastapi import APIRouter
from fastapi import Depends
from fastapi import HTTPException
from fastapi import Query

from sqlalchemy.orm import Session

from app.dependencies import get_db
from app.dependencies import get_current_user

from app.crud.alerts import get_alerts
from app.crud.alerts import get_alert_by_id
from app.crud.alerts import resolve_alert
from app.crud.alerts import get_alert_stats

from app.schemas.schemas import AlertResponse
from app.schemas.schemas import AlertStatsResponse
from app.models.models import AlertSeverity
from app.models.models import AlertType

router = APIRouter(
    prefix="/alerts",
    tags=["Alerts"],
)


@router.get(
    "",
    response_model=list[AlertResponse],
)
def list_alerts(
    skip: int = Query(default=0, ge=0),
    limit: int = Query(default=20, ge=1, le=100),
    alert_type: AlertType | None = Query(default=None),
    severity: AlertSeverity | None = Query(default=None),
    status: Literal["OPEN", "RESOLVED"] | None = Query(default=None),
    start_date: date | None = Query(default=None),
    end_date: date | None = Query(default=None),
    current_user=Depends(get_current_user),
    db: Session = Depends(get_db),
):
    if start_date is not None and end_date is not None and start_date > end_date:
        raise HTTPException(
            status_code=422,
            detail="start_date must be on or before end_date",
        )
    return get_alerts(
        db,
        user_id=current_user.id,
        skip=skip,
        limit=limit,
        alert_type=alert_type,
        severity=severity,
        resolved=(
            None if status is None else status == "RESOLVED"
        ),
        start_date=start_date,
        end_date=end_date,
        include_global=bool(current_user.is_admin),
    )


@router.get(
    "/stats",
    response_model=AlertStatsResponse,
)
def alert_stats(
    current_user=Depends(get_current_user),
    db: Session = Depends(get_db),
):
    return get_alert_stats(
        db,
        user_id=current_user.id,
        include_global=bool(current_user.is_admin),
    )


@router.get(
    "/{alert_id}",
    response_model=AlertResponse,
)
def get_alert(
    alert_id: int,
    current_user=Depends(get_current_user),
    db: Session = Depends(get_db),
):
    alert = get_alert_by_id(
        db,
        alert_id,
        user_id=current_user.id,
        include_global=bool(current_user.is_admin),
    )

    if not alert:
        raise HTTPException(
            status_code=404,
            detail="Alert not found",
        )

    return alert


@router.patch(
    "/{alert_id}/resolve",
    response_model=AlertResponse,
)
def mark_resolved(
    alert_id: int,
    current_user=Depends(get_current_user),
    db: Session = Depends(get_db),
):
    alert = get_alert_by_id(
        db,
        alert_id,
        user_id=current_user.id,
        include_global=bool(current_user.is_admin),
    )

    if not alert:
        raise HTTPException(
            status_code=404,
            detail="Alert not found",
        )

    return resolve_alert(
        db,
        alert,
        user_id=current_user.id,
        include_global=bool(current_user.is_admin),
    )