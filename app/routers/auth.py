import hashlib
import logging
import secrets

from fastapi import APIRouter
from fastapi import Depends
from fastapi import HTTPException
from fastapi import Request
from fastapi import Response
from fastapi import status
from app.rate_limit import limiter

from sqlalchemy.orm import Session

from app.auth_utils import hash_password
from app.auth_utils import verify_password
from app.auth_utils import create_access_token
from app.crud.user import create_user
from app.crud.user import get_user_by_email
from app.crud.user import get_user_by_username
from app.crud.authentication_attempts import record_authentication_attempt
from app.crud.api_keys import create_api_key
from app.crud.api_keys import generate_api_key
from app.crud.api_keys import get_api_keys_for_user
from app.crud.api_keys import hash_api_key
from app.crud.api_keys import revoke_api_key
from app.dependencies import get_db
from app.dependencies import get_current_jwt_user
from app.schemas.schemas import UserCreate
from app.schemas.schemas import UserResponse
from fastapi.security import OAuth2PasswordRequestForm
from app.schemas.schemas import Token
from app.redis_client import get_redis
from app.dependencies import get_current_user
from app.schemas.schemas import APIKeyCreate
from app.schemas.schemas import APIKeyIssuedResponse
from app.schemas.schemas import APIKeyResponse

logger = logging.getLogger(__name__)
WS_TICKET_TTL_SECONDS = 30


router = APIRouter(
    prefix="/auth",
    tags=["Authentication"],
)


def _client_ip(request: Request) -> str:
    client = request.client
    if client is None or not client.host:
        return "unknown"
    return client.host[:100]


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
@limiter.limit("15/minute")
def login(
    request: Request,
    form_data: OAuth2PasswordRequestForm = Depends(),
    db: Session = Depends(get_db),
):
    source = _client_ip(request)
    user = get_user_by_username(
        db,
        form_data.username,
    )

    if not user:
        record_authentication_attempt(
            db=db,
            source=source,
            outcome="FAILURE",
        )
        raise HTTPException(
            status_code=401,
            detail="Invalid credentials",
        )

    if not verify_password(
        form_data.password,
        user.hashed_password,
    ):
        record_authentication_attempt(
            db=db,
            source=source,
            outcome="FAILURE",
            user_id=user.id,
        )
        raise HTTPException(
            status_code=401,
            detail="Invalid credentials",
        )

    access_token = create_access_token(
        {
            "sub": user.username,
        }
    )
    record_authentication_attempt(
        db=db,
        source=source,
        outcome="SUCCESS",
        user_id=user.id,
    )

    return {
        "access_token": access_token,
        "token_type": "bearer",
    }


@router.post(
    "/api-keys",
    response_model=APIKeyIssuedResponse,
    status_code=status.HTTP_201_CREATED,
)
def issue_api_key(
    key_data: APIKeyCreate,
    response: Response,
    current_user=Depends(get_current_jwt_user),
    db: Session = Depends(get_db),
):
    api_key = generate_api_key()
    record = create_api_key(
        db=db,
        user_id=current_user.id,
        name=key_data.name,
        key_hash=hash_api_key(api_key),
    )
    response.headers["Cache-Control"] = "no-store"
    return {
        "id": record.id,
        "name": record.name,
        "created_at": record.created_at,
        "revoked_at": record.revoked_at,
        "api_key": api_key,
    }


@router.get(
    "/api-keys",
    response_model=list[APIKeyResponse],
)
def list_api_keys(
    current_user=Depends(get_current_jwt_user),
    db: Session = Depends(get_db),
):
    return get_api_keys_for_user(db, current_user.id)


@router.delete(
    "/api-keys/{key_id}",
    status_code=status.HTTP_204_NO_CONTENT,
)
def revoke_user_api_key(
    key_id: str,
    current_user=Depends(get_current_jwt_user),
    db: Session = Depends(get_db),
):
    if not revoke_api_key(db, key_id, current_user.id):
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="API key not found",
        )
    return Response(status_code=status.HTTP_204_NO_CONTENT)


@router.post("/ws-ticket")
async def create_websocket_ticket(
    response: Response,
    current_user=Depends(get_current_user),
):
    response.headers["Cache-Control"] = "no-store"
    ticket = secrets.token_urlsafe(32)
    ticket_key = "websocket-ticket:" + hashlib.sha256(
        ticket.encode("utf-8")
    ).hexdigest()
    redis = get_redis()
    try:
        stored = await redis.set(
            ticket_key,
            current_user.username,
            ex=WS_TICKET_TTL_SECONDS,
            nx=True,
        )
        if not stored:
            raise HTTPException(
                status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
                detail="Unable to issue a WebSocket ticket",
            )
    except HTTPException:
        raise
    except Exception as exc:
        logger.exception("Unable to issue WebSocket ticket")
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail="WebSocket authentication is temporarily unavailable",
        ) from exc
    finally:
        await redis.aclose()

    return {"ticket": ticket, "expires_in": WS_TICKET_TTL_SECONDS}