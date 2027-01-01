from datetime import datetime, timezone
import json
import math
from typing import Annotated, Any

from pydantic import BaseModel
from pydantic import ConfigDict
from pydantic import EmailStr
from pydantic import Field
from pydantic import field_validator

from app.enums import SeverityLevel
from app.models.models import AlertSeverity
from app.models.models import AlertType

MAX_EVENT_METADATA_BYTES = 64 * 1024
MAX_EVENT_METADATA_DEPTH = 16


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
    source: str = Field(max_length=100)
    severity: SeverityLevel
    message: str = Field(max_length=1000)
    timestamp: datetime | None = None
    metadata: dict[str, Any] | None = None
    idempotency_key: str | None = Field(default=None, max_length=255)

    @field_validator("metadata")
    @classmethod
    def validate_metadata(
        cls, value: dict[str, Any] | None
    ) -> dict[str, Any] | None:
        if value is None:
            return None

        def validate_value(item: Any, depth: int) -> None:
            if depth > MAX_EVENT_METADATA_DEPTH:
                raise ValueError(
                    f"metadata nesting must not exceed {MAX_EVENT_METADATA_DEPTH}"
                )
            if isinstance(item, dict):
                if any(not isinstance(key, str) for key in item):
                    raise ValueError("metadata object keys must be strings")
                for child in item.values():
                    validate_value(child, depth + 1)
            elif isinstance(item, list):
                for child in item:
                    validate_value(child, depth + 1)
            elif item is None or isinstance(item, (str, bool, int)):
                return
            elif isinstance(item, float) and math.isfinite(item):
                return
            else:
                raise ValueError("metadata must contain JSON-compatible values")

        validate_value(value, 1)
        try:
            metadata_size = len(
                json.dumps(
                    value,
                    ensure_ascii=False,
                    separators=(",", ":"),
                    allow_nan=False,
                ).encode("utf-8")
            )
        except (TypeError, ValueError, RecursionError) as exc:
            raise ValueError("metadata must contain JSON-compatible values") from exc
        if metadata_size > MAX_EVENT_METADATA_BYTES:
            raise ValueError(
                f"metadata must not exceed {MAX_EVENT_METADATA_BYTES} UTF-8 bytes"
            )
        return value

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


class APIKeyCreate(BaseModel):
    name: str = Field(min_length=1, max_length=64)

    @field_validator("name")
    @classmethod
    def validate_name(cls, value: str) -> str:
        normalized = value.strip()
        if not normalized:
            raise ValueError("name must not be blank")
        return normalized


class APIKeyResponse(BaseModel):
    id: str
    name: str
    created_at: datetime
    revoked_at: datetime | None

    model_config = ConfigDict(from_attributes=True)


class APIKeyIssuedResponse(APIKeyResponse):
    api_key: str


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