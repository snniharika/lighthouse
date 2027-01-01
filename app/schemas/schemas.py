from datetime import datetime, timezone
from typing import Annotated, Any

from pydantic import BaseModel
from pydantic import ConfigDict
from pydantic import EmailStr
from pydantic import Field
from pydantic import field_validator

from app.enums import SeverityLevel
from app.models.models import AlertSeverity
from app.models.models import AlertType


# User Schemas
class UserCreate(BaseModel):
    username: str
    email: EmailStr
    password: str


class UserLogin(BaseModel):
    username: str
    password: str


class UserResponse(BaseModel):
    id: int
    username: str
    email: EmailStr
    created_at: datetime

    model_config = ConfigDict(
        from_attributes=True
    )


# Event Schemas
class EventCreate(BaseModel):
    source: str
    severity: SeverityLevel
    message: str
    timestamp: datetime | None = None
    metadata: dict[str, Any] | None = None
    idempotency_key: str | None = Field(default=None, max_length=255)

    @field_validator("timestamp")
    @classmethod
    def validate_timestamp_timezone(cls, value: datetime | None) -> datetime | None:
        if value is not None and value.tzinfo is None:
            raise ValueError("timestamp must include a timezone")
        if value is not None:
            return value.astimezone(timezone.utc)
        return value


class EventResponse(BaseModel):
    id: int
    source: str
    severity: SeverityLevel
    message: str
    timestamp: datetime
    user_id: int
    metadata: dict[str, Any] | None = Field(
        default=None,
        validation_alias="event_metadata",
    )

    model_config = ConfigDict(
        from_attributes=True
    )


EventBatch = Annotated[list[EventCreate], Field(min_length=1, max_length=100)]


# Auth Schemas
class Token(BaseModel):
    access_token: str
    token_type: str


class TokenData(BaseModel):
    username: str | None = None


# Alert Schemas
class AlertResponse(BaseModel):
    id: int
    alert_type: AlertType
    severity: AlertSeverity
    source_identifier: str | None
    description: str
    created_at: datetime
    resolved: bool

    model_config = ConfigDict(
        from_attributes=True
    )



class AlertStatsResponse(BaseModel):
    total_alerts: int
    resolved_alerts: int
    unresolved_alerts: int
    high_severity_alerts: int
    critical_severity_alerts: int