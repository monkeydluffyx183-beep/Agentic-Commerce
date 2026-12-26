"""Agent registration + delegated grant issuance (prompt.md s16-18).

The session token returned by POST /api/agents/{id}/grants is the bearer token
an MCP client uses. It is shown exactly once: only its SHA-256 hash is stored
(identity/grants.py:create_agent_session), so it can never be re-read from the
database afterwards.
"""
from __future__ import annotations

from datetime import datetime
from decimal import Decimal

from agent_commerce.core.errors import NotFoundError, ValidationError
from agent_commerce.core.types import AgentGrantStatus, AgentKind, Scope, UserRole
from agent_commerce.db.models import Agent, AgentGrant, AgentSession, Merchant, User
from agent_commerce.identity.agents import (
    create_agent,
    create_grant,
    delete_agent,
    delete_agent_grant,
    revoke_grant,
)
from agent_commerce.identity.grants import create_agent_session
from fastapi import APIRouter, Depends
from pydantic import BaseModel, Field
from sqlalchemy import or_, select
from sqlalchemy.ext.asyncio import AsyncSession

from api.app.deps import current_admin, current_user, get_db

_CUSTOMER_SCOPES = [
    Scope.CATALOG_READ,
    Scope.INVENTORY_READ,
    Scope.CART_READ,
    Scope.CART_WRITE,
    Scope.CHECKOUT_CREATE,
    Scope.PAYMENT_REQUEST,
    Scope.ORDERS_READ,
    Scope.PROFILE_READ,
]

router = APIRouter()
# Mounted separately at /api/grants (the contract puts revoke under /grants/{id}).
grants_router = APIRouter()


class CreateAgentRequest(BaseModel):
    name: str = Field(min_length=1, max_length=255)
    description: str | None = Field(default=None, max_length=1000)
    # "shopper" (default) or "merchant_companion" -- routing/UX label only,
    # see core.types.AgentKind. Validated against the enum below.
    kind: str = Field(default="shopper", max_length=30)


class AssignCustomerRequest(BaseModel):
    """Admin grants a customer the right to use one of the admin's agents."""

    user_id: str = Field(min_length=1, max_length=36)
    # Optional per-customer tightening; None means "defer to the customer's own
    # Policy" (policy/engine.py:_tighter only ever narrows, never widens).
    scopes: list[str] | None = None
    expires_at: datetime | None = None
    max_transaction_amount: Decimal | None = None
    daily_spend_limit: Decimal | None = None
    approval_threshold: Decimal | None = None


class CreateGrantRequest(BaseModel):
    merchant_id: str = Field(min_length=1, max_length=36)
    scopes: list[str] = Field(min_length=1)
    expires_at: datetime | None = None
    max_transaction_amount: Decimal | None = None
    daily_spend_limit: Decimal | None = None
    approval_threshold: Decimal | None = None
    allowed_categories: list[str] | None = None
    blocked_categories: list[str] | None = None


def _agent_payload(a: Agent) -> dict:
    return {
        "id": a.id,
        "name": a.name,
        "description": a.description,
        "kind": a.kind.value,
        "created_at": a.created_at.isoformat(),
    }


def _grant_payload(g: AgentGrant, *, has_session: bool) -> dict:
    return {
        "id": g.id,
        "grant_id": g.id,
        "agent_id": g.agent_id,
        "merchant_id": g.merchant_id,
        "status": g.status.value,
        "scopes": list(g.scopes),
        "expires_at": g.expires_at.isoformat() if g.expires_at else None,
        "max_transaction_amount": str(g.max_transaction_amount) if g.max_transaction_amount is not None else None,
        "daily_spend_limit": str(g.daily_spend_limit) if g.daily_spend_limit is not None else None,
        "approval_threshold": str(g.approval_threshold) if g.approval_threshold is not None else None,
        "allowed_categories": g.allowed_categories,
        "blocked_categories": g.blocked_categories,
        "has_session": has_session,
        "created_at": g.created_at.isoformat(),
    }


async def _load_owned_agent(db: AsyncSession, agent_id: str, user: User) -> Agent:
    agent = await db.get(Agent, agent_id)
    if agent is None or agent.user_id != user.id:
        # Not found vs. not yours are deliberately indistinguishable here.
        raise NotFoundError(f"agent {agent_id} not found", agent_id=agent_id)
    return agent


@router.post("")
async def create_agent_endpoint(
    req: CreateAgentRequest, user: User = Depends(current_admin), db: AsyncSession = Depends(get_db)
):
    try:
        kind = AgentKind(req.kind)
    except ValueError as exc:
        raise ValidationError(f"unknown agent kind: {req.kind!r}", kind=req.kind) from exc
    agent = await create_agent(db, user_id=user.id, name=req.name, description=req.description, kind=kind)
    return _agent_payload(agent)


@router.get("")
async def list_agents(user: User = Depends(current_user), db: AsyncSession = Depends(get_db)):
    """Agents the caller can act with -- which differs by role.

    An admin sees the agents they own (they created them). A customer owns none,
    so filtering on `Agent.user_id` returned an empty list and left the chat
    page's agent picker blank even after an admin had assigned them one. What a
    customer can actually use is defined by their ACTIVE AgentGrants (the same
    thing routes/chat.py authorizes against), so list those instead.
    """
    # One SELECT with an OR, not a union() of two ORM selects: union() yields
    # raw Row tuples rather than Agent instances, so `a.id` raised
    # AttributeError: 'str' object has no attribute 'id'.
    granted_agent_ids = select(AgentGrant.agent_id).where(
        AgentGrant.user_id == user.id,
        AgentGrant.status == AgentGrantStatus.ACTIVE,
    )
    rows = await db.scalars(
        select(Agent)
        .where(or_(Agent.user_id == user.id, Agent.id.in_(granted_agent_ids)))
        .order_by(Agent.created_at.desc())
    )
    return [_agent_payload(a) for a in rows]


@router.get("/{agent_id}/grants")
async def list_grants(
    agent_id: str, user: User = Depends(current_user), db: AsyncSession = Depends(get_db)
):
    await _load_owned_agent(db, agent_id, user)
    rows = list(
        await db.scalars(
            select(AgentGrant)
            .where(AgentGrant.agent_id == agent_id, AgentGrant.user_id == user.id)
            .order_by(AgentGrant.created_at.desc())
        )
    )
    payloads = []
    for g in rows:
        session_id = await db.scalar(
            select(AgentSession.id).where(AgentSession.agent_grant_id == g.id).limit(1)
        )
        payloads.append(_grant_payload(g, has_session=session_id is not None))
    return payloads


@router.post("/{agent_id}/grants")
async def create_grant_endpoint(
    agent_id: str,
    req: CreateGrantRequest,
    user: User = Depends(current_admin),
    db: AsyncSession = Depends(get_db),
):
    await _load_owned_agent(db, agent_id, user)

    merchant = await db.get(Merchant, req.merchant_id)
    if merchant is None or merchant.owner_user_id != user.id:
        raise NotFoundError(f"merchant {req.merchant_id} not found", merchant_id=req.merchant_id)

    try:
        scopes = [Scope(s) for s in req.scopes]
    except ValueError as exc:
        raise ValidationError(f"unknown scope in request: {exc}", scopes=req.scopes) from exc

    grant = await create_grant(
        db,
        user_id=user.id,
        agent_id=agent_id,
        merchant_id=req.merchant_id,
        scopes=scopes,
        expires_at=req.expires_at,
        max_transaction_amount=req.max_transaction_amount,
        daily_spend_limit=req.daily_spend_limit,
        approval_threshold=req.approval_threshold,
        allowed_categories=req.allowed_categories,
        blocked_categories=req.blocked_categories,
    )
    _record, token = await create_agent_session(db, agent_grant_id=grant.id)
    return {
        "grant_id": grant.id,
        # Shown exactly once -- only its hash is persisted.
        "session_token": token,
        "grant": _grant_payload(grant, has_session=True),
    }


@router.get("/customers")
async def list_customers(
    _admin: User = Depends(current_admin), db: AsyncSession = Depends(get_db)
):
    """Customers an admin can assign to an agent.

    Route ordering note: this is declared before any `/{agent_id}/...` path so
    "customers" is not swallowed as an agent id.
    """
    rows = await db.scalars(
        select(User).where(User.role == UserRole.CUSTOMER).order_by(User.created_at.desc())
    )
    return [
        {
            "user_id": u.id,
            "email": u.email,
            "display_name": u.display_name,
            "shopify_customer_id": u.shopify_customer_id,
            "created_at": u.created_at.isoformat(),
        }
        for u in rows
    ]


@router.post("/{agent_id}/assign")
async def assign_customer(
    agent_id: str,
    req: AssignCustomerRequest,
    admin: User = Depends(current_admin),
    db: AsyncSession = Depends(get_db),
):
    """Let a customer use one of this admin's agents.

    Mechanically this is just an AgentGrant whose `user_id` is the CUSTOMER
    rather than the agent's owner. That is what `AgentGrant.user_id` already
    means -- identity/grants.py:resolve_request_context sets
    `RequestContext.user_id = grant.user_id`, so every downstream ownership and
    policy check (carts, checkouts, approvals, daily spend) resolves to the
    customer. One agent can therefore serve many customers, each isolated from
    the others, with no change to the commerce layer.
    """
    # Called for its side effect: raises NotFoundError unless this admin owns
    # the agent. The agent object itself is not needed beyond that check.
    await _load_owned_agent(db, agent_id, admin)

    customer = await db.get(User, req.user_id)
    if customer is None:
        raise NotFoundError(f"user {req.user_id} not found", user_id=req.user_id)
    if customer.role != UserRole.CUSTOMER:
        raise ValidationError(
            "only customer accounts can be assigned to an agent",
            user_id=req.user_id,
            role=customer.role.value,
        )

    # The merchant comes from the admin's own merchant, not from the request --
    # a customer must never be able to influence which store they act against.
    merchant = await db.scalar(
        select(Merchant)
        .where(Merchant.owner_user_id == admin.id)
        .order_by(Merchant.created_at.desc())
    )
    if merchant is None:
        raise ValidationError(
            "create a merchant before assigning customers to an agent", agent_id=agent_id
        )

    try:
        scopes = [Scope(s) for s in req.scopes] if req.scopes else list(_CUSTOMER_SCOPES)
    except ValueError as exc:
        raise ValidationError(f"unknown scope in request: {exc}", scopes=req.scopes) from exc

    # An agent assigned to a customer must never be able to approve its own
    # purchases -- that is the whole point of the approval threshold. The
    # default _CUSTOMER_SCOPES already excludes it, but this route also
    # accepts an explicit scope list from the request body, so the ban is
    # enforced here rather than relying on the default. Scope.APPROVAL_DECIDE
    # is only ever appropriate on a grant a human drives personally (their own
    # Claude/ChatGPT client) -- see core/types.py:Scope.APPROVAL_DECIDE.
    if Scope.APPROVAL_DECIDE in scopes:
        raise ValidationError(
            "approval:decide cannot be granted on a customer assignment -- it would let the "
            "agent approve its own purchases, bypassing the approval threshold entirely",
            scopes=[s.value for s in scopes],
        )

    # Reuse an existing active grant rather than stacking duplicates when an
    # admin re-assigns the same customer.
    existing = await db.scalar(
        select(AgentGrant).where(
            AgentGrant.agent_id == agent_id,
            AgentGrant.user_id == customer.id,
            AgentGrant.status == "active",
        )
    )
    if existing is not None:
        return {
            "grant_id": existing.id,
            "already_assigned": True,
            "customer": {"user_id": customer.id, "email": customer.email},
            "grant": _grant_payload(existing, has_session=True),
        }

    grant = await create_grant(
        db,
        user_id=customer.id,  # the delegating principal is the CUSTOMER
        agent_id=agent_id,
        merchant_id=merchant.id,
        scopes=scopes,
        expires_at=req.expires_at,
        max_transaction_amount=req.max_transaction_amount,
        daily_spend_limit=req.daily_spend_limit,
        approval_threshold=req.approval_threshold,
    )
    await create_agent_session(db, agent_grant_id=grant.id)
    return {
        "grant_id": grant.id,
        "already_assigned": False,
        "customer": {"user_id": customer.id, "email": customer.email},
        "grant": _grant_payload(grant, has_session=True),
    }


@grants_router.post("/{grant_id}/revoke")
async def revoke_grant_endpoint(
    grant_id: str, user: User = Depends(current_admin), db: AsyncSession = Depends(get_db)
):
    grant = await db.get(AgentGrant, grant_id)
    if grant is None or grant.user_id != user.id:
        raise NotFoundError(f"agent grant {grant_id} not found", grant_id=grant_id)
    revoked = await revoke_grant(db, grant_id)
    return _grant_payload(revoked, has_session=True)


@grants_router.delete("/{grant_id}")
async def delete_grant_endpoint(
    grant_id: str, user: User = Depends(current_admin), db: AsyncSession = Depends(get_db)
):
    """Hard-deletes the grant when nothing references it (no session, no
    cart/checkout/approval created under it); otherwise falls back to revoke
    (see identity/agents.py:delete_agent_grant). The response's `outcome`
    field tells the admin honestly which one happened."""
    grant = await db.get(AgentGrant, grant_id)
    if grant is None or grant.user_id != user.id:
        raise NotFoundError(f"agent grant {grant_id} not found", grant_id=grant_id)
    result, outcome = await delete_agent_grant(db, grant_id=grant_id)
    if outcome == "deleted":
        return {"outcome": "deleted", "grant_id": grant_id}
    return {"outcome": "revoked", "grant": _grant_payload(result, has_session=True)}


@router.delete("/{agent_id}")
async def delete_agent_endpoint(
    agent_id: str, user: User = Depends(current_admin), db: AsyncSession = Depends(get_db)
):
    """Hard-deletes an Agent. Only possible once it has zero grants at all
    (active or revoked) -- delete/revoke every grant first (see
    identity/agents.py:delete_agent)."""
    await _load_owned_agent(db, agent_id, user)
    await delete_agent(db, agent_id=agent_id)
    return {"deleted": True, "agent_id": agent_id}
