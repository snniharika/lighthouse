from collections.abc import Generator
from sqlalchemy.orm import Session
from app.database import SessionLocal

from fastapi import Depends
from fastapi import HTTPException
from fastapi.security import OAuth2PasswordBearer
from sqlalchemy.orm import Session

from app.auth_utils import verify_access_token
from app.crud.user import get_user_by_username

def get_db() -> Generator[Session, None, None]:
    db = SessionLocal()

    try:
        yield db

    finally:
        db.close()


oauth2_scheme = OAuth2PasswordBearer(
    tokenUrl="/auth/login"
)

#depending on get_current_user will means JWT validation, user lookup and authentication all in 1 fn, before the route executes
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
        raise HTTPException(
            status_code=401,
            detail="Invalid token",
        )

    user = get_user_by_username(
        db,
        username,
    )

    if user is None:
        raise HTTPException(
            status_code=401,
            detail="User not found",
        )

    return user