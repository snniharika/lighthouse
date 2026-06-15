from datetime import datetime

from pydantic import BaseModel
from pydantic import ConfigDict
from pydantic import EmailStr
from app.models.models import AlertSeverity
from app.models.models import AlertType

from app.enums import SeverityLevel

# (API layer)
# to define the http request and response bodies 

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


class EventResponse(BaseModel):
    id: int
    source: str
    severity: SeverityLevel
    message: str
    timestamp: datetime
    user_id: int

    model_config = ConfigDict(
        from_attributes=True
    )

class Token(BaseModel):
    access_token: str
    token_type: str


class TokenData(BaseModel):
    username: str | None = None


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


class AlertResolveResponse(BaseModel):
    message: str