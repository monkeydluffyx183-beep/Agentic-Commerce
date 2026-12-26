"""Agent identity + AgentGrant CRUD (prompt.md s16-18)."""
from __future__ import annotations

from datetime import datetime
from decimal import Decimal

from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from agent_commerce.core.errors import InvalidStateTransitionError, NotFoundError
from agent_commerce.core.types import AgentGrantStatus, AgentKind, Scope
from agent_commerce.db.models import (
    Agent,
    AgentGrant,
    AgentSession,
    Approval,
    Cart,
    Checkout,
)


async def create_agent(
    session: AsyncSession,
    *,
    user_id: str,
    name: str,
    description: str | None = None,
    kind: AgentKind = AgentKind.SHOPPER,
) -> Agent:
    agent = Agent(user_id=user_id, name=name, description=description, kind=kind)
    session.add(agent)
    await session.flush()
    return agent


async def get_agent(session: AsyncSession, agent_id: str) -> Agent:
    agent = await session.get(Agent, agent_id)
    if agent is None:
        raise NotFoundError(f"agent {agent_id} not found", agent_id=agent_id)
    return agent


async def create_grant(
    session: AsyncSession,
    *,
    user_id: str,
    agent_id: str,
    merchant_id: str,
    scopes: list[Scope],
    expires_at: datetime | None = None,
    max_transaction_amount: Decimal | None = None,
    daily_spend_limit: Decimal | None = None,
    approval_threshold: Decimal | None = None,
    allowed_categories: list[str] | None = None,
    blocked_categories: list[str] | None = None,
) -> AgentGrant:
    grant = AgentGrant(
        user_id=user_id,
        agent_id=agent_id,
        merchant_id=merchant_id,
        scopes=[s.value for s in scopes],
        expires_at=expires_at,
        max_transaction_amount=max_transaction_amount,
        daily_spend_limit=daily_spend_limit,
        approval_threshold=approval_threshold,
        allowed_categories=allowed_categories,
        blocked_categories=blocked_categories,
    )
    session.add(grant)
    await session.flush()
    return grant


async def revoke_grant(session: AsyncSession, grant_id: str) -> AgentGrant:
    grant = await session.get(AgentGrant, grant_id)
    if grant is None:
        raise NotFoundError(f"agent grant {grant_id} not found", grant_id=grant_id)
    grant.status = AgentGrantStatus.REVOKED
    await session.flush()
    return grant


async def _grant_has_dependent_rows(session: AsyncSession, grant_id: str, agent_id: str, user_id: str) -> bool:
    """True if hard-deleting this grant would violate a FK: any AgentSession
    pointing at the grant, or any Cart/Checkout/Approval created under this
    exact agent+user pairing (those rows reference Agent, not AgentGrant
    directly, but a grant is meaningless to keep isolated from the resources
    it authorized)."""
    session_count = await session.scalar(
        select(func.count()).select_from(AgentSession).where(AgentSession.agent_grant_id == grant_id)
    )
    if session_count:
        return True
    for model in (Cart, Checkout, Approval):
        count = await session.scalar(
            select(func.count()).select_from(model).where(model.agent_id == agent_id, model.user_id == user_id)
        )
        if count:
            return True
    return False


async def delete_agent_grant(session: AsyncSession, *, grant_id: str) -> tuple[AgentGrant, str]:
    """Hard-deletes a grant when nothing references it (no AgentSession, no
    Cart/Checkout/Approval created under it); otherwise falls back to the
    existing revoke behavior, since FK constraints on those tables would
    reject a hard delete outright. Returns (grant, "deleted" | "revoked") so
    the caller can report honestly which one happened -- a silent
    revoke-instead-of-delete would look like the delete request was ignored."""
    grant = await session.get(AgentGrant, grant_id)
    if grant is None:
        raise NotFoundError(f"agent grant {grant_id} not found", grant_id=grant_id)

    if await _grant_has_dependent_rows(session, grant_id, grant.agent_id, grant.user_id):
        grant.status = AgentGrantStatus.REVOKED
        await session.flush()
        return grant, "revoked"

    await session.delete(grant)
    await session.flush()
    return grant, "deleted"


async def delete_agent(session: AsyncSession, *, agent_id: str) -> None:
    """Hard-deletes an Agent only when it has zero AgentGrant rows at all
    (active or revoked) -- AgentGrant.agent_id is NOT NULL with no cascade,
    so any remaining grant would make the delete fail at the DB level
    anyway; this checks first so the caller gets a clear, typed error
    instead of an IntegrityError."""
    agent = await session.get(Agent, agent_id)
    if agent is None:
        raise NotFoundError(f"agent {agent_id} not found", agent_id=agent_id)

    grant_count = await session.scalar(
        select(func.count()).select_from(AgentGrant).where(AgentGrant.agent_id == agent_id)
    )
    if grant_count:
        raise InvalidStateTransitionError(
            f"agent {agent_id} still has {grant_count} grant(s) -- delete or let them be revoked first",
            agent_id=agent_id,
            grant_count=grant_count,
        )

    await session.delete(agent)
    await session.flush()
