"""Database engine and session: synchronous SQLAlchemy 2 with psycopg 3, sync routes in a thread pool."""

from collections.abc import Iterator
from functools import lru_cache

from sqlalchemy import Engine, create_engine
from sqlalchemy.orm import DeclarativeBase, Session, sessionmaker

from cradle.core.config import get_settings


class Base(DeclarativeBase):
    pass


def sqlalchemy_url(url: str) -> str:
    # Railway gives postgres:// or postgresql://; SQLAlchemy needs the psycopg 3 driver named.
    for prefix in ("postgres://", "postgresql://"):
        if url.startswith(prefix):
            return "postgresql+psycopg://" + url[len(prefix) :]
    return url


@lru_cache
def get_engine() -> Engine:
    return create_engine(
        sqlalchemy_url(get_settings().database_url),
        pool_pre_ping=True,
        pool_size=10,
        max_overflow=10,
        pool_timeout=10,  # fail a request after 10 s instead of queueing it for 30
        hide_parameters=True,  # errors and logs never carry bound values (question or document text)
    )


@lru_cache
def session_factory() -> sessionmaker[Session]:
    return sessionmaker(bind=get_engine(), expire_on_commit=False)


def get_db() -> Iterator[Session]:
    with session_factory()() as session:
        yield session
