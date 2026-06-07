from fastapi import APIRouter
from fastapi import Depends
from fastapi import HTTPException
from fastapi import Request
from app.rate_limit import limiter

from sqlalchemy.orm import Session

from app.auth_utils import hash_password
from app.auth_utils import verify_password
from app.auth_utils import create_access_token
from app.crud.user import create_user
from app.crud.user import get_user_by_email
from app.crud.user import get_user_by_username
from app.dependencies import get_db
from app.schemas.schemas import UserCreate
from app.schemas.schemas import UserResponse
from fastapi.security import OAuth2PasswordRequestForm
from app.schemas.schemas import Token


router = APIRouter(
    prefix="/auth",
    tags=["Authentication"],
)

#can check with curl <url> (curl sends GET req to the mentioned url)
@router.post(
    "/register",
    response_model=UserResponse, #coz register fn must match UserResponse schema for security
    status_code=201, #Resource Created
)
def register(
    user_data: UserCreate,
    db: Session = Depends(get_db),
):
    existing_user = get_user_by_username(
        db,
        user_data.username,
    )

    if existing_user:
        raise HTTPException(
            status_code=400,
            detail="Username already exists",
        )

    existing_email = get_user_by_email(
        db,
        user_data.email,
    )

    if existing_email:
        raise HTTPException(
            status_code=400,
            detail="Email already exists",
        )

    hashed_password = hash_password(
        user_data.password,
    )

    user = create_user(
        db=db,
        username=user_data.username,
        email=user_data.email,
        hashed_password=hashed_password,
    )

    return user


@router.post(
    "/login",
    response_model=Token,
)
@limiter.limit("5/minute")
def login(
    request: Request,
    form_data: OAuth2PasswordRequestForm = Depends(),
    db: Session = Depends(get_db),
):
    user = get_user_by_username(
        db,
        form_data.username,
    )

    if not user:
        raise HTTPException(
            status_code=401,
            detail="Invalid credentials",
        )

    if not verify_password(
        form_data.password,
        user.hashed_password,
    ):
        raise HTTPException(
            status_code=401,
            detail="Invalid credentials",
        )

    access_token = create_access_token(
        {
            "sub": user.username,
        }
    )

    return {
        "access_token": access_token,
        "token_type": "bearer",
    }