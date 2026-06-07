from datetime import datetime
from datetime import timedelta
from datetime import timezone

from jose import JWTError
from jose import jwt
from passlib.context import CryptContext
# has methods like hash and verify for passwords

SECRET_KEY = "CHANGE_THIS_LATER"
ALGORITHM = "HS256"
ACCESS_TOKEN_EXPIRE_MINUTES = 30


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