import hashlib
import secrets
from datetime import datetime
from datetime import timezone

from sqlalchemy.orm import Session

from app.models.models import APIKey

API_KEY_PREFIX = "lhk_"


def generate_api_key() -> str:
    return API_KEY_PREFIX + secrets.token_urlsafe(32)


def hash_api_key(api_key: str) -> str:
    return hashlib.sha256(api_key.encode("utf-8")).hexdigest()


def get_active_api_key_by_hash(db: Session, key_hash: str) -> APIKey | None:
    return (
        db.query(APIKey)
        .filter(
            APIKey.key_hash == key_hash,
            APIKey.revoked_at.is_(None),
        )
        .first()
    )


def create_api_key(
    db: Session,
    user_id: int,
    name: str,
    key_hash: str,
) -> APIKey:
    api_key = APIKey(
        user_id=user_id,
        name=name,
        key_hash=key_hash,
    )
    db.add(api_key)
    db.commit()
    db.refresh(api_key)
    return api_key


def get_api_keys_for_user(db: Session, user_id: int) -> list[APIKey]:
    return (
        db.query(APIKey)
        .filter(APIKey.user_id == user_id)
        .order_by(APIKey.created_at.desc(), APIKey.id)
        .all()
    )


def revoke_api_key(
    db: Session,
    key_id: str,
    user_id: int,
) -> bool:
    api_key = (
        db.query(APIKey)
        .filter(
            APIKey.id == key_id,
            APIKey.user_id == user_id,
            APIKey.revoked_at.is_(None),
        )
        .first()
    )
    if api_key is None:
        return False

    api_key.revoked_at = datetime.now(timezone.utc)
    db.commit()
    return True
