from collections.abc import Generator
import hmac
import logging
import os

from fastapi import Depends
from fastapi import Header
from fastapi import HTTPException
from fastapi import status
from fastapi.security import HTTPAuthorizationCredentials
from fastapi.security import HTTPBearer
from fastapi.security import OAuth2PasswordBearer
from sqlalchemy.orm import Session

from app.auth_utils import verify_access_token
from app.crud.user import get_user_by_id
from app.crud.user import get_user_by_username
from app.database import SessionLocal
from app.pipeline_metrics import INGESTION_AUTH_FAILURES

logger = logging.getLogger(__name__)


def _credentials_exception() -> HTTPException:
    return HTTPException(
        status_code=status.HTTP_401_UNAUTHORIZED,
        detail="Could not validate credentials",
        headers={"WWW-Authenticate": "Bearer"},
    )


def get_db() -> Generator[Session, None, None]:
    db = SessionLocal()

    try:
        yield db

    finally:
        db.close()


oauth2_scheme = OAuth2PasswordBearer(
    tokenUrl="/auth/login"
)
ingestion_bearer_scheme = HTTPBearer(auto_error=False)


def _collector_configuration() -> tuple[str | None, int | None]:
    token = os.getenv("FLUENT_BIT_INGEST_TOKEN", "").strip()
    raw_user_id = os.getenv("FLUENT_BIT_INGEST_USER_ID", "").strip()
    if not token and not raw_user_id:
        return None, None
    if not token or not raw_user_id:
        raise ValueError(
            "FLUENT_BIT_INGEST_TOKEN and FLUENT_BIT_INGEST_USER_ID "
            "must be configured together"
        )
    if len(token.encode("utf-8")) < 32:
        raise ValueError(
            "FLUENT_BIT_INGEST_TOKEN must be at least 32 bytes long"
        )
    if not raw_user_id.isascii() or not raw_user_id.isdigit():
        raise ValueError("FLUENT_BIT_INGEST_USER_ID must be a positive integer")
    user_id = int(raw_user_id)
    if user_id <= 0:
        raise ValueError("FLUENT_BIT_INGEST_USER_ID must be a positive integer")
    return token, user_id


FLUENT_BIT_INGEST_TOKEN, FLUENT_BIT_INGEST_USER_ID = _collector_configuration()


def get_event_ingestion_user(
    credentials: HTTPAuthorizationCredentials | None = Depends(
        ingestion_bearer_scheme
    ),
    collector_token: str | None = Header(
        default=None,
        alias="X-Lighthouse-Ingestion-Token",
    ),
    db: Session = Depends(get_db),
):
    if collector_token is not None:
        if credentials is not None:
            INGESTION_AUTH_FAILURES.inc()
            raise _credentials_exception()
        configured_token = FLUENT_BIT_INGEST_TOKEN
        if configured_token is None or not hmac.compare_digest(
            collector_token.encode("utf-8"),
            configured_token.encode("utf-8"),
        ):
            INGESTION_AUTH_FAILURES.inc()
            logger.warning("Collector authentication failed")
            raise _credentials_exception()

        user = get_user_by_id(db, FLUENT_BIT_INGEST_USER_ID)
        if user is None:
            logger.error("Configured Fluent Bit owner does not exist")
            raise HTTPException(
                status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
                detail="Collector identity is unavailable",
            )
        return user

    if credentials is None:
        INGESTION_AUTH_FAILURES.inc()
        raise _credentials_exception()
    return get_current_user(token=credentials.credentials, db=db)


# Depending on get_current_user means JWT validation, user lookup, and
# authentication all run before the route executes.
def get_current_user(
    token: str = Depends(
        oauth2_scheme
    ),
    db: Session = Depends(
        get_db
    ),
):
    username = verify_access_token(
        token
    )

    if username is None:
        raise _credentials_exception()

    user = get_user_by_username(
        db,
        username,
    )

    if user is None:
        logger.warning("Authentication failed: subject no longer exists")
        raise _credentials_exception()

    return user


def get_current_admin(current_user=Depends(get_current_user)):
    if not current_user.is_admin:
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="Administrator access required",
        )
    return current_user