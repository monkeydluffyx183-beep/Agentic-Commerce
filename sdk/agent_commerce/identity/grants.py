"""Resolve a bearer credential to a RequestContext, and enforce scope/ownership.

This is the security boundary described in prompt.md s16/s17/s34: every MCP or
API request must resolve user_id/agent_id/merchant_id/scopes from a verified
AgentSession row -- never from a client-supplied header. `require_scope` and
`require_ownership` are called by commerce/* before touching any resource.
"""
from __future__ import annotations

import hashlib
import secrets
from datetime import UTC, datetime

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from agent_commerce.core.errors import AuthorizationError, OwnershipError, ScopeError
from agent_commerce.core.types import AgentGrantStatus, RequestContext, Scope
from agent_commerce.db.models import AgentGrant, AgentSession


def _hash_token(token: str) -> str:
    return hashlib.sha256(token.encode("utf-8")).hexdigest()


def generate_session_token() -> str:
    return secrets.token_urlsafe(32)


async def create_agent_session(session: AsyncSession, *, agent_grant_id: str) -> tuple[AgentSession, str]:
    token = generate_session_token()
    record = AgentSession(agent_grant_id=agent_grant_id, token_hash=_hash_token(token))
    session.add(record)
    await session.flush()
    return record, token


async def resolve_request_context(
    session: AsyncSession, *, session_token: str, request_id: str
) -> RequestContext:
    """The single entry point for turning a bearer token into a trusted identity.
    Raises AuthorizationError for any invalid/expired/revoked credential -- never
    returns a partially-resolved context."""
    token_hash = _hash_token(session_token)
    agent_session = await session.scalar(
        select(AgentSession).where(AgentSession.token_hash == token_hash)
    )
    if agent_session is None or agent_session.revoked_at is not None:
        raise AuthorizationError("invalid or revoked session token")

    grant = await session.get(AgentGrant, agent_session.agent_grant_id)
    if grant is None:
        raise AuthorizationError("agent grant not found for session")
    if grant.status != AgentGrantStatus.ACTIVE:
        raise AuthorizationError(f"agent grant is {grant.status.value}, not active")
    if grant.expires_at is not None and grant.expires_at < datetime.now(UTC):
        raise AuthorizationError("agent grant has expired")

    agent_session.last_seen_at = datetime.now(UTC)

    return RequestContext(
        user_id=grant.user_id,
        agent_id=grant.agent_id,
        merchant_id=grant.merchant_id,
        agent_grant_id=grant.id,
        scopes=frozenset(Scope(s) for s in grant.scopes),
        session_id=agent_session.id,
        request_id=request_id,
    )


def require_scope(ctx: RequestContext, scope: Scope) -> None:
    if scope not in ctx.scopes:
        raise ScopeError(f"missing required scope {scope.value}", required_scope=scope.value)


def require_ownership(
    requesting_user_id: str, *, resource_user_id: str, resource_type: str, resource_id: str
) -> None:
    """The check preventing user A's agent from touching user B's resources
    (prompt.md s17/s56). Every commerce/* function that loads a Cart/Checkout/
    Order by id must call this immediately after the load.

    Takes a plain user_id rather than a full RequestContext: dashboard routes
    resolve identity from the human user's session cookie (api/app/deps.py:
    current_user), which has no agent_id/scopes/session_id to construct a
    RequestContext from, but still needs the identical ownership check an MCP
    agent call uses. Pass `ctx.user_id` from agent call sites."""
    if resource_user_id != requesting_user_id:
        raise OwnershipError(
            f"{resource_type} {resource_id} does not belong to user {requesting_user_id}",
            resource_type=resource_type,
            resource_id=resource_id,
        )
