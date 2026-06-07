from auth_utils import create_access_token
from auth_utils import hash_password
from auth_utils import verify_password

password = "secret123"

hashed_password = hash_password(password)

print("HASH:")
print(hashed_password)

print("\nVERIFY:")
print(
    verify_password(
        password,
        hashed_password,
    )
)

print("\nTOKEN:")
print(
    create_access_token(
        {"sub": "niharika"}
    )
)