"""Unit tests for identity/agents.py's delete_agent_grant/delete_agent:
hard-delete when nothing references the row, fall back to revoke when a
Cart/Checkout/Approval/AgentSession would make a hard delete violate a FK.
"""
from __future__ import annotations

from decimal import Decimal

import pytest
from agent_commerce.commerce import cart as cart_svc
from agent_commerce.commerce import catalog as catalog_svc
from agent_commerce.core.errors import InvalidStateTransitionError, NotFoundError
from agent_commerce.core.types import AgentGrantStatus, Scope
from agent_commerce.db.models import Agent, AgentGrant
from agent_commerce.identity.agents import (
    create_agent,
    create_grant,
    delete_agent,
    delete_agent_grant,
)
from agent_commerce.identity.grants import create_agent_session

from tests.fakes import make_product_dto


@pytest.mark.asyncio
async def test_delete_agent_grant_hard_deletes_when_unused(identity_factory, db_session):
    ctx = await identity_factory.build_context()
    agent = await create_agent(db_session, user_id=ctx.user_id, name="Fresh Agent")
    grant = await create_grant(
        db_session, user_id=ctx.user_id, agent_id=agent.id, merchant_id=ctx.merchant_id,
        scopes=[Scope.CATALOG_READ],
    )
    # No AgentSession, no Cart/Checkout/Approval created under this grant yet.
    result, outcome = await delete_agent_grant(db_session, grant_id=grant.id)
    assert outcome == "deleted"
    assert await db_session.get(AgentGrant, grant.id) is None


@pytest.mark.asyncio
async def test_delete_agent_grant_falls_back_to_revoke_when_session_exists(identity_factory, db_session):
    ctx = await identity_factory.build_context()
    agent = await create_agent(db_session, user_id=ctx.user_id, name="Agent")
    grant = await create_grant(
        db_session, user_id=ctx.user_id, agent_id=agent.id, merchant_id=ctx.merchant_id,
        scopes=[Scope.CATALOG_READ],
    )
    await create_agent_session(db_session, agent_grant_id=grant.id)

    result, outcome = await delete_agent_grant(db_session, grant_id=grant.id)
    assert outcome == "revoked"
    assert result.status == AgentGrantStatus.REVOKED
    # Still exists in the DB -- a revoke, not a delete.
    assert await db_session.get(AgentGrant, grant.id) is not None


@pytest.mark.asyncio
async def test_delete_agent_grant_falls_back_to_revoke_when_cart_exists(
    identity_factory, db_session, fake_shopify
):
    """The identity_factory-built context's grant already has a session
    (build_context always creates one), so use its own agent_id/user_id to
    create a cart and confirm that alone is also enough to force revoke."""
    ctx = await identity_factory.build_context()
    dto = make_product_dto(title="Widget", price=Decimal("500"))
    fake_shopify.add_product(dto)
    product = await catalog_svc.upsert_product_projection(db_session, merchant_id=ctx.merchant_id, dto=dto)
    variant = product.variants[0]
    await cart_svc.create_cart(db_session, ctx, lines=[{"variant_id": variant.id, "quantity": 1}])

    result, outcome = await delete_agent_grant(db_session, grant_id=ctx.agent_grant_id)
    assert outcome == "revoked"


@pytest.mark.asyncio
async def test_delete_agent_grant_not_found_raises(db_session):
    with pytest.raises(NotFoundError):
        await delete_agent_grant(db_session, grant_id="does-not-exist")


@pytest.mark.asyncio
async def test_delete_agent_hard_deletes_when_no_grants(identity_factory, db_session):
    ctx = await identity_factory.build_context()
    agent = await create_agent(db_session, user_id=ctx.user_id, name="No Grants Agent")
    await delete_agent(db_session, agent_id=agent.id)
    assert await db_session.get(Agent, agent.id) is None


@pytest.mark.asyncio
async def test_delete_agent_rejected_when_grants_exist(identity_factory, db_session):
    ctx = await identity_factory.build_context()
    agent = await create_agent(db_session, user_id=ctx.user_id, name="Has A Grant")
    await create_grant(
        db_session, user_id=ctx.user_id, agent_id=agent.id, merchant_id=ctx.merchant_id,
        scopes=[Scope.CATALOG_READ],
    )
    with pytest.raises(InvalidStateTransitionError):
        await delete_agent(db_session, agent_id=agent.id)
    # Never deleted -- the check must happen before any DB mutation.
    assert await db_session.get(Agent, agent.id) is not None


@pytest.mark.asyncio
async def test_delete_agent_rejected_even_with_only_revoked_grants(identity_factory, db_session):
    """A revoked grant row still exists in the DB and still FKs to the
    agent -- delete_agent must count ALL grants, not just active ones."""
    ctx = await identity_factory.build_context()
    agent = await create_agent(db_session, user_id=ctx.user_id, name="Revoked Grant Agent")
    grant = await create_grant(
        db_session, user_id=ctx.user_id, agent_id=agent.id, merchant_id=ctx.merchant_id,
        scopes=[Scope.CATALOG_READ],
    )
    grant.status = AgentGrantStatus.REVOKED
    await db_session.flush()

    with pytest.raises(InvalidStateTransitionError):
        await delete_agent(db_session, agent_id=agent.id)


@pytest.mark.asyncio
async def test_delete_agent_not_found_raises(db_session):
    with pytest.raises(NotFoundError):
        await delete_agent(db_session, agent_id="does-not-exist")
