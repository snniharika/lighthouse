from datetime import datetime
from datetime import timedelta
from datetime import timezone
import os

from dotenv import load_dotenv
from jose import JWTError
from jose import jwt
from passlib.context import CryptContext
# has methods like hash and verify for passwords

load_dotenv()

MIN_SECRET_KEY_BYTES = 32
ALLOWED_JWT_ALGORITHMS = frozenset({"HS256", "HS384", "HS512"})
MAX_ACCESS_TOKEN_EXPIRE_MINUTES = 1440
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


# dict is in form { user: "abc" }
def create_access_token(
    data: dict,
) -> str:
    to_encode = data.copy()        #never modify original data obj

    # timestamp of expiration
    expire = datetime.now(
        timezone.utc
    ) + timedelta(
        minutes=ACCESS_TOKEN_EXPIRE_MINUTES
    )

    to_encode.update(
        {"exp": expire}
    )

    encoded_jwt = jwt.encode(
        to_encode,
        SECRET_KEY,
        algorithm=ALGORITHM,
    )

    return encoded_jwt

#std jwt claims:-
#sub = Subject (user)
#exp = Expiration
#iat = Issued At
#nbf = Not Before

#Token Data + Secret Key=Digital Signature

def verify_access_token(
    token: str,
):
    try:
        payload = jwt.decode(
            token,
            SECRET_KEY,
            algorithms=[ALGORITHM],
        )

        username = payload.get(
            "sub"
        )

        if username is None:
            return None

        return username

    except JWTError:
        return None