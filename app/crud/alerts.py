from sqlalchemy.orm import Session

from app.models.models import Alert
from app.models.models import AlertSeverity
from app.models.models import AlertType


def create_alert(
    db: Session,
    alert_type: AlertType,
    severity: AlertSeverity,
    source_identifier: str | None,
    description: str,
) -> Alert:
    alert = Alert(
        alert_type=alert_type,
        severity=severity,
        source_identifier=source_identifier,
        description=description,
    )

    db.add(alert)
    db.commit()
    db.refresh(alert)

    return alert