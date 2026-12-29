from dotenv import load_dotenv
from sqlalchemy import create_engine
from sqlalchemy.engine import make_url
from sqlalchemy.exc import ArgumentError
from sqlalchemy.orm import DeclarativeBase
from sqlalchemy.orm import sessionmaker

import os


load_dotenv()


def _load_database_url() -> str:
    database_url = (os.getenv("DATABASE_URL") or "").strip()

    if not database_url:
        raise ValueError("DATABASE_URL is not set")

    try:
        parsed_url = make_url(database_url)
    except ArgumentError as exc:
        raise ValueError("DATABASE_URL is not a valid SQLAlchemy URL") from exc

    if parsed_url.get_backend_name() != "postgresql":
        raise ValueError("DATABASE_URL must use the postgresql dialect")

    if not parsed_url.database:
        raise ValueError("DATABASE_URL must specify a database name")

    return database_url


DATABASE_URL = _load_database_url()


engine = create_engine(
    DATABASE_URL,
    echo=False,
)


SessionLocal = sessionmaker(
    autocommit=False,
    autoflush=False,
    bind=engine,
)


class Base(DeclarativeBase):
    pass


def get_db():
    db = SessionLocal()

    try:
        yield db
    finally:
        db.close()