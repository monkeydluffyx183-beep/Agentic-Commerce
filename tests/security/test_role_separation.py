"""Two-role security tests: admin (store operator) vs customer (shopper).

The role is a property of the stored account, never something a request can
assert (see core/types.py:UserRole and api/app/routes/auth.py). These tests
cover the boundary at the layer where it is actually enforced:

  - `api/app/deps.py:current_admin` gates store-operator routes.
  - `api/app/routes/chat.py:_resolve_agent_context` treats an ACTIVE AgentGrant
    as the authorization to use an agent, so an admin-created agent can serve
    many customers.
  - The commerce layer's existing `require_ownership` keeps one customer out of
    another's carts/checkouts, unchanged by the role work.

Deliberately exercises the SDK/dependency layer rather than spinning up HTTP:
these are the functions the routes delegate to, and testing them directly keeps
the suite fast and credential-free.
"""
from __future__ import annotations

import uuid
from decimal import Decimal

import pytest
from agent_commerce.commerce import cart as cart_svc
from agent_commerce.commerce import catalog as catalog_svc
from agent_commerce.core.errors import OwnershipError
from agent_commerce.core.types import AgentGrantStatus, RequestContext, Scope, UserRole
from agent_commerce.db.models import AgentGrant, Merchant, Policy, User
from agent_commerce.identity.agents import create_agent, create_grant
from agent_commerce.identity.grants import (
    create_agent_session,
    resolve_request_context,
)
from fastapi import HTTPException
from sqlalchemy import select

from tests.fakes import make_product_dto


async def _make_user(db, *, role: UserRole, email: str | None = None) -> User:
    user = User(
        email=email or f"{role.value}-{uuid.uuid4().hex[:8]}@example.com",
        display_name=f"Test {role.value}",
        role=role,
    )
    db.add(user)
    await db.flush()
    return user


async def _make_policy(db, user: User) -> Policy:
    policy = Policy(
        user_id=user.id,
        version=1,
        is_active=True,
        max_transaction_amount=Decimal("5000"),
        daily_spend_limit=Decimal("15000"),
        approval_threshold=Decimal("2000"),
        allowed_categories=[],
        blocked_categories=[],
    )
    db.add(policy)
    await db.flush()
    return policy


# ---------------------------------------------------------------------------
# The role column itself
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_role_defaults_to_customer(db_session):
    """The safer role is what you get by omission -- a User created without an
    explicit role must never come out an admin."""
    user = User(email=f"default-{uuid.uuid4().hex[:8]}@example.com")
    db_session.add(user)
    await db_session.flush()
    assert user.role == UserRole.CUSTOMER


@pytest.mark.asyncio
async def test_role_survives_a_real_db_round_trip(db_session):
    """Guards the _str_enum() mapping: a plain String column silently returns a
    bare `str` on reload, making `.role.value` raise AttributeError (see the
    comment on db/models.py:_str_enum)."""
    user = await _make_user(db_session, role=UserRole.ADMIN)
    user_id = user.id
    db_session.expunge(user)

    reloaded = await db_session.get(User, user_id)
    assert isinstance(reloaded.role, UserRole)
    assert reloaded.role is UserRole.ADMIN
    assert reloaded.role.value == "admin"


# ---------------------------------------------------------------------------
# current_admin dependency
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_current_admin_allows_admin(db_session):
    from api.app.deps import current_admin

    admin = await _make_user(db_session, role=UserRole.ADMIN)
    assert await current_admin(user=admin) is admin


@pytest.mark.asyncio
async def test_current_admin_rejects_customer_with_403(db_session):
    """A customer hitting a store-operator route gets 403, not 401 (they ARE
    authenticated) and not 500."""
    from api.app.deps import current_admin

    customer = await _make_user(db_session, role=UserRole.CUSTOMER)
    with pytest.raises(HTTPException) as exc_info:
        await current_admin(user=customer)
    assert exc_info.value.status_code == 403


# ---------------------------------------------------------------------------
# One admin agent serving many customers
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_grant_on_admin_agent_resolves_to_the_customer(db_session):
    """The core mechanism of the whole feature.

    An admin owns the Agent; a grant is issued with the CUSTOMER as `user_id`.
    resolve_request_context must then hand back a context acting as the
    customer -- that is what makes carts, checkouts, approvals, and daily-spend
    tracking land on the shopper rather than the store operator.
    """
    admin = await _make_user(db_session, role=UserRole.ADMIN)
    customer = await _make_user(db_session, role=UserRole.CUSTOMER)
    await _make_policy(db_session, customer)

    merchant = Merchant(owner_user_id=admin.id, name="Admin Store", status="active")
    db_session.add(merchant)
    await db_session.flush()

    agent = await create_agent(db_session, user_id=admin.id, name="Shared Agent")
    grant = await create_grant(
        db_session,
        user_id=customer.id,  # delegating principal is the customer
        agent_id=agent.id,
        merchant_id=merchant.id,
        scopes=[Scope.CATALOG_READ, Scope.CART_WRITE, Scope.CART_READ],
    )
    _record, token = await create_agent_session(db_session, agent_grant_id=grant.id)

    ctx = await resolve_request_context(db_session, session_token=token, request_id="req-role-1")

    assert ctx.user_id == customer.id, "context must act as the customer, not the agent's owner"
    assert ctx.user_id != admin.id
    assert ctx.agent_id == agent.id, "while still using the admin's agent"
    assert ctx.merchant_id == merchant.id


@pytest.mark.asyncio
async def test_one_agent_serves_two_customers_independently(db_session):
    """Two customers, one admin-created agent: each gets a context scoped to
    themselves. Nothing in the model forbids N grants per agent."""
    admin = await _make_user(db_session, role=UserRole.ADMIN)
    merchant = Merchant(owner_user_id=admin.id, name="Store", status="active")
    db_session.add(merchant)
    await db_session.flush()
    agent = await create_agent(db_session, user_id=admin.id, name="Shared Agent")

    contexts = {}
    for _ in range(2):
        customer = await _make_user(db_session, role=UserRole.CUSTOMER)
        await _make_policy(db_session, customer)
        grant = await create_grant(
            db_session,
            user_id=customer.id,
            agent_id=agent.id,
            merchant_id=merchant.id,
            scopes=[Scope.CATALOG_READ, Scope.CART_WRITE, Scope.CART_READ],
        )
        _r, token = await create_agent_session(db_session, agent_grant_id=grant.id)
        ctx = await resolve_request_context(
            db_session, session_token=token, request_id=f"req-{customer.id[:8]}"
        )
        contexts[customer.id] = ctx

    assert len(contexts) == 2
    for customer_id, ctx in contexts.items():
        assert ctx.user_id == customer_id
        assert ctx.agent_id == agent.id  # same agent
    # And the two contexts are genuinely different principals.
    user_ids = {ctx.user_id for ctx in contexts.values()}
    assert len(user_ids) == 2


@pytest.mark.asyncio
async def test_revoked_grant_blocks_the_customer(db_session):
    """Un-assigning is real: a revoked grant must stop resolving."""
    from agent_commerce.core.errors import AuthorizationError

    admin = await _make_user(db_session, role=UserRole.ADMIN)
    customer = await _make_user(db_session, role=UserRole.CUSTOMER)
    merchant = Merchant(owner_user_id=admin.id, name="Store", status="active")
    db_session.add(merchant)
    await db_session.flush()
    agent = await create_agent(db_session, user_id=admin.id, name="Agent")
    grant = await create_grant(
        db_session,
        user_id=customer.id,
        agent_id=agent.id,
        merchant_id=merchant.id,
        scopes=[Scope.CATALOG_READ],
    )
    _r, token = await create_agent_session(db_session, agent_grant_id=grant.id)

    grant.status = AgentGrantStatus.REVOKED
    await db_session.flush()

    with pytest.raises(AuthorizationError):
        await resolve_request_context(db_session, session_token=token, request_id="req-revoked")


# ---------------------------------------------------------------------------
# Customer-vs-customer isolation still holds
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_customer_cannot_read_another_customers_cart(db_session, fake_shopify):
    """The role work must not weaken prompt.md s56's cross-user boundary. Two
    customers sharing ONE admin agent still cannot see each other's carts."""
    admin = await _make_user(db_session, role=UserRole.ADMIN)
    merchant = Merchant(owner_user_id=admin.id, name="Store", status="active")
    db_session.add(merchant)
    await db_session.flush()
    agent = await create_agent(db_session, user_id=admin.id, name="Shared Agent")

    async def context_for(customer: User) -> RequestContext:
        await _make_policy(db_session, customer)
        grant = await create_grant(
            db_session,
            user_id=customer.id,
            agent_id=agent.id,
            merchant_id=merchant.id,
            scopes=[Scope.CATALOG_READ, Scope.CART_WRITE, Scope.CART_READ],
        )
        _r, token = await create_agent_session(db_session, agent_grant_id=grant.id)
        return await resolve_request_context(
            db_session, session_token=token, request_id=f"req-{customer.id[:8]}"
        )

    customer_a = await _make_user(db_session, role=UserRole.CUSTOMER)
    customer_b = await _make_user(db_session, role=UserRole.CUSTOMER)
    ctx_a = await context_for(customer_a)
    ctx_b = await context_for(customer_b)

    dto = make_product_dto(title="Shared Item", price=Decimal("500"))
    fake_shopify.add_product(dto)
    product = await catalog_svc.upsert_product_projection(
        db_session, merchant_id=merchant.id, dto=dto
    )
    variant = product.variants[0]

    cart_a = await cart_svc.create_cart(
        db_session, ctx_a, lines=[{"variant_id": variant.id, "quantity": 1}]
    )

    with pytest.raises(OwnershipError):
        await cart_svc.get_cart(db_session, ctx_b, cart_id=cart_a.id)

    # Sanity: the owner is not falsely denied.
    assert (await cart_svc.get_cart(db_session, ctx_a, cart_id=cart_a.id)).id == cart_a.id


# ---------------------------------------------------------------------------
# Shopify customer mirroring degrades gracefully
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_shopify_customer_creation_returns_id(fake_shopify):
    cid = await fake_shopify.create_customer(email="shopper@example.com", display_name="Ada Lovelace")
    assert cid and cid.startswith("gid://shopify/Customer/")
    assert fake_shopify.created_customers[0]["email"] == "shopper@example.com"


@pytest.mark.asyncio
async def test_shopify_refusal_is_a_typed_error_callers_can_swallow(fake_shopify):
    """The live store currently refuses this (no write_customers scope, no
    protected-customer-data approval). Registration must be able to catch it as
    an AgentCommerceError and carry on -- a local customer still works."""
    from agent_commerce.core.errors import AgentCommerceError, ShopifyProtectedDataError

    fake_shopify.fail_create_customer = True
    with pytest.raises(ShopifyProtectedDataError) as exc_info:
        await fake_shopify.create_customer(email="x@example.com")
    assert isinstance(exc_info.value, AgentCommerceError)


# ---------------------------------------------------------------------------
# Assignment bookkeeping
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_reassigning_the_same_customer_does_not_stack_grants(db_session):
    """The assign route reuses an existing active grant. Verifies the query it
    relies on finds that grant rather than creating a duplicate."""
    admin = await _make_user(db_session, role=UserRole.ADMIN)
    customer = await _make_user(db_session, role=UserRole.CUSTOMER)
    merchant = Merchant(owner_user_id=admin.id, name="Store", status="active")
    db_session.add(merchant)
    await db_session.flush()
    agent = await create_agent(db_session, user_id=admin.id, name="Agent")

    await create_grant(
        db_session,
        user_id=customer.id,
        agent_id=agent.id,
        merchant_id=merchant.id,
        scopes=[Scope.CATALOG_READ],
    )

    existing = await db_session.scalar(
        select(AgentGrant).where(
            AgentGrant.agent_id == agent.id,
            AgentGrant.user_id == customer.id,
            AgentGrant.status == AgentGrantStatus.ACTIVE,
        )
    )
    assert existing is not None, "an active grant must be findable for reuse"


@pytest.mark.asyncio
async def test_customers_are_listable_by_role(db_session):
    """What GET /api/agents/customers relies on: filtering users by role."""
    await _make_user(db_session, role=UserRole.ADMIN)
    c1 = await _make_user(db_session, role=UserRole.CUSTOMER)
    c2 = await _make_user(db_session, role=UserRole.CUSTOMER)

    rows = list(await db_session.scalars(select(User).where(User.role == UserRole.CUSTOMER)))
    ids = {u.id for u in rows}
    assert {c1.id, c2.id} <= ids
    assert all(u.role == UserRole.CUSTOMER for u in rows)
