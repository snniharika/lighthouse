from datetime import datetime
from datetime import timedelta
from datetime import timezone
import logging
import math
import os
from uuid import uuid4

from dotenv import load_dotenv
from jose import ExpiredSignatureError
from jose import JWTError
from jose import jwt
from jose.exceptions import JWTClaimsError
from passlib.context import CryptContext
# has methods like hash and verify for passwords

load_dotenv()

logger = logging.getLogger(__name__)

MIN_SECRET_KEY_BYTES = 32
ALLOWED_JWT_ALGORITHMS = frozenset({"HS256", "HS384", "HS512"})
MAX_ACCESS_TOKEN_EXPIRE_MINUTES = 1440
ACCESS_TOKEN_TYPE = "access"
_WEAK_SECRET_MARKERS = (
    "change_this",
    "changeme",
    "your-secret-key",
    "replace-me",
    "placeholder",
)


def _load_secret_key() -> str:
    secret_key = os.getenv("JWT_SECRET_KEY")

    if not secret_key or not secret_key.strip():
        raise ValueError("JWT_SECRET_KEY is not set")

    if secret_key != secret_key.strip():
        raise ValueError(
            "JWT_SECRET_KEY must not contain leading or trailing whitespace"
        )

    if len(secret_key.encode("utf-8")) < MIN_SECRET_KEY_BYTES:
        raise ValueError(
            f"JWT_SECRET_KEY must be at least {MIN_SECRET_KEY_BYTES} bytes long"
        )

    lowered = secret_key.lower()
    if any(marker in lowered for marker in _WEAK_SECRET_MARKERS):
        raise ValueError("JWT_SECRET_KEY appears to be a placeholder value")

    # Basic sanity check against repeated characters; not proof of randomness.
    if len(set(secret_key)) < 8:
        raise ValueError("JWT_SECRET_KEY does not have sufficient entropy")

    return secret_key


def _load_algorithm() -> str:
    algorithm = os.getenv("JWT_ALGORITHM", "HS256").strip()

    if not algorithm or algorithm not in ALLOWED_JWT_ALGORITHMS:
        allowed = ", ".join(sorted(ALLOWED_JWT_ALGORITHMS))
        raise ValueError(
            f"JWT_ALGORITHM must be one of: {allowed}"
        )

    return algorithm


def _load_access_token_expire_minutes() -> int:
    raw_value = os.getenv("ACCESS_TOKEN_EXPIRE_MINUTES", "30").strip()

    if not raw_value.isascii() or not raw_value.isdigit():
        raise ValueError(
            "ACCESS_TOKEN_EXPIRE_MINUTES must be a positive integer"
        )

    minutes = int(raw_value)

    if minutes <= 0 or minutes > MAX_ACCESS_TOKEN_EXPIRE_MINUTES:
        raise ValueError(
            "ACCESS_TOKEN_EXPIRE_MINUTES must be an integer between 1 and "
            f"{MAX_ACCESS_TOKEN_EXPIRE_MINUTES}"
        )

    return minutes


SECRET_KEY = _load_secret_key()
ALGORITHM = _load_algorithm()
ACCESS_TOKEN_EXPIRE_MINUTES = _load_access_token_expire_minutes()


pwd_context = CryptContext(
    schemes=["bcrypt"],
    deprecated="auto",
)

def hash_password(password: str) -> str:
    return pwd_context.hash(password)


def verify_password(
    plain_password: str,
    hashed_password: str,
) -> bool:
    return pwd_context.verify(
        plain_password,
        hashed_password,
    )


# dict is in form { "sub": "<username>" }
def create_access_token(
    data: dict,
) -> str:
    subject = data.get("sub")
    if not isinstance(subject, str) or not subject.strip():
        raise ValueError("Token subject 'sub' must be a non-empty string")

    to_encode = data.copy()        # never modify original data obj

    now = datetime.now(timezone.utc)
    issued_at = int(now.timestamp())
    expire = int(
        (now + timedelta(minutes=ACCESS_TOKEN_EXPIRE_MINUTES)).timestamp()
    )

    to_encode.update(
        {
            "exp": expire,
            "iat": issued_at,
            "nbf": issued_at,
            "jti": str(uuid4()),
            "type": ACCESS_TOKEN_TYPE,
        }
    )

    encoded_jwt = jwt.encode(
        to_encode,
        SECRET_KEY,
        algorithm=ALGORITHM,
    )

    return encoded_jwt

# std jwt claims:
# sub = Subject (user)
# exp = Expiration
# iat = Issued At
# nbf = Not Before
# jti = JWT ID

# Token Data + Secret Key = Digital Signature


def _is_valid_numeric_date(value: object) -> bool:
    return (
        isinstance(value, (int, float))
        and not isinstance(value, bool)
        and math.isfinite(value)
    )


def verify_access_token(
    token: str,
) -> str | None:
    if not isinstance(token, str) or not token.strip():
        logger.warning("JWT verification failed: empty or non-string token")
        return None

    try:
        payload = jwt.decode(
            token,
            SECRET_KEY,
            algorithms=[ALGORITHM],
            options={
                "require_exp": True,
                "require_iat": True,
                "require_sub": True,
            },
        )
    except ExpiredSignatureError:
        logger.info("JWT verification failed: token expired")
        return None
    except JWTClaimsError:
        logger.warning("JWT verification failed: invalid claims")
        return None
    except (JWTError, TypeError, OverflowError):
        logger.warning("JWT verification failed: invalid token")
        return None

    if payload.get("type") != ACCESS_TOKEN_TYPE:
        logger.warning("JWT verification failed: invalid token type")
        return None

    now_ts = int(datetime.now(timezone.utc).timestamp())
    issued_at = payload.get("iat")
    if not _is_valid_numeric_date(issued_at) or issued_at > now_ts:
        logger.warning("JWT verification failed: invalid iat claim")
        return None

    if "nbf" in payload:
        not_before = payload.get("nbf")
        if not _is_valid_numeric_date(not_before) or not_before > now_ts:
            logger.warning("JWT verification failed: invalid nbf claim")
            return None

    username = payload.get("sub")
    if not isinstance(username, str) or not username.strip():
        logger.warning("JWT verification failed: invalid sub claim")
        return None

    return username