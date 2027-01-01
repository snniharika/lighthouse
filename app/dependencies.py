from collections.abc import Generator
import hmac
import logging
import os

from fastapi import Depends
from fastapi import Header
from fastapi import HTTPException
from fastapi import Request
from fastapi import status
from fastapi.security import HTTPAuthorizationCredentials
from fastapi.security import HTTPBearer
from fastapi.security import OAuth2PasswordBearer
from starlette.concurrency import run_in_threadpool
from sqlalchemy.orm import Session

from app.api_abuse import observe_api_key_request
from app.auth_utils import verify_access_token
from app.crud.api_keys import API_KEY_PREFIX
from app.crud.api_keys import get_active_api_key_by_hash
from app.crud.api_keys import hash_api_key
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


async def get_event_ingestion_user(
    request: Request,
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

        user = await run_in_threadpool(
            get_user_by_id,
            db,
            FLUENT_BIT_INGEST_USER_ID,
        )
        if user is None:
            logger.error("Configured Fluent Bit owner does not exist")
            raise HTTPException(
                status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
                detail="Collector identity is unavailable",
            )
        request.state.auth_credential_type = "collector"
        return user

    if credentials is None:
        INGESTION_AUTH_FAILURES.inc()
        raise _credentials_exception()
    return await _authenticate_and_track(
        token=credentials.credentials,
        db=db,
        request=request,
    )


def _get_authenticated_user(
    token: str,
    db: Session,
    request: Request,
):
    if token.startswith(API_KEY_PREFIX):
        api_key = get_active_api_key_by_hash(db, hash_api_key(token))
        if api_key is None:
            raise _credentials_exception()
        user = get_user_by_id(db, api_key.user_id)
        if user is None:
            raise _credentials_exception()
        request.state.auth_credential_type = "api_key"
        request.state.api_abuse_context = {
            "user_id": user.id,
            "credential_id": api_key.id,
        }
        return user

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

    request.state.auth_credential_type = "jwt"
    return user


async def _authenticate_and_track(
    token: str,
    db: Session,
    request: Request,
):
    user = await run_in_threadpool(
        _get_authenticated_user,
        token,
        db,
        request,
    )
    context = getattr(request.state, "api_abuse_context", None)
    if context is not None:
        await observe_api_key_request(
            user_id=context["user_id"],
            credential_id=context["credential_id"],
        )
    return user


async def get_current_user(
    request: Request,
    token: str = Depends(oauth2_scheme),
    db: Session = Depends(get_db),
):
    return await _authenticate_and_track(
        token=token,
        db=db,
        request=request,
    )


def get_current_jwt_user(
    request: Request,
    current_user=Depends(get_current_user),
):
    if getattr(request.state, "auth_credential_type", "jwt") != "jwt":
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="API keys cannot manage API credentials",
        )
    return current_user


def get_current_admin(current_user=Depends(get_current_user)):
    if not current_user.is_admin:
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="Administrator access required",
        )
    return current_user