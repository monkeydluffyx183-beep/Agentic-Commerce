"""Declarative base and async engine/session factory shared by every module.

All ORM models live in db/models.py and inherit from `Base`. Async throughout:
SQLAlchemy 2.x async ORM + psycopg[binary]'s async mode (not asyncpg), matching
the FastAPI async stack. psycopg's async mode requires SelectorEventLoop; see
agent_commerce/__init__.py for the Windows event loop policy fix this implies.
"""
from __future__ import annotations

from datetime import UTC, datetime

from sqlalchemy import MetaData
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker, create_async_engine
from sqlalchemy.orm import DeclarativeBase

NAMING_CONVENTION = {
    "ix": "ix_%(column_0_label)s",
    "uq": "uq_%(table_name)s_%(column_0_name)s",
    "ck": "ck_%(table_name)s_%(constraint_name)s",
    "fk": "fk_%(table_name)s_%(column_0_name)s_%(referred_table_name)s",
    "pk": "pk_%(table_name)s",
}


class Base(DeclarativeBase):
    metadata = MetaData(naming_convention=NAMING_CONVENTION)


def utcnow() -> datetime:
    return datetime.now(UTC)


_engine = None
_session_factory: async_sessionmaker[AsyncSession] | None = None


def get_engine():
    global _engine
    if _engine is None:
        from agent_commerce.config import get_config

        _engine = create_async_engine(get_config().database_url, pool_pre_ping=True)
    return _engine


def get_session_factory() -> async_sessionmaker[AsyncSession]:
    global _session_factory
    if _session_factory is None:
        _session_factory = async_sessionmaker(get_engine(), expire_on_commit=False, class_=AsyncSession)
    return _session_factory


async def get_session() -> AsyncSession:
    """FastAPI dependency: yield a session per request. Use as:

        async def route(session: AsyncSession = Depends(get_session_dep)):
    """
    factory = get_session_factory()
    async with factory() as session:
        yield session


def reset_engine_cache() -> None:
    """Test helper for switching DATABASE_URL between test runs."""
    global _engine, _session_factory
    _engine = None
    _session_factory = None
