"""User account CRUD. Thin wrapper over db.models.User -- no business logic."""
from __future__ import annotations

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from agent_commerce.core.errors import NotFoundError
from agent_commerce.db.models import User


async def create_user(
    session: AsyncSession, *, email: str, display_name: str | None = None, password_hash: str | None = None
) -> User:
    user = User(email=email, display_name=display_name, password_hash=password_hash)
    session.add(user)
    await session.flush()
    return user


async def get_user(session: AsyncSession, user_id: str) -> User:
    user = await session.get(User, user_id)
    if user is None:
        raise NotFoundError(f"user {user_id} not found", user_id=user_id)
    return user


async def get_user_by_email(session: AsyncSession, email: str) -> User | None:
    return await session.scalar(select(User).where(User.email == email))
