from collections.abc import Generator
import logging

from fastapi import Depends
from fastapi import HTTPException
from fastapi import status
from fastapi.security import OAuth2PasswordBearer
from sqlalchemy.orm import Session

from app.auth_utils import verify_access_token
from app.crud.user import get_user_by_username
from app.database import SessionLocal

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