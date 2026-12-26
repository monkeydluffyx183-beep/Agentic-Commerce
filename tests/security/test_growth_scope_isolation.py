"""A shopper-scoped grant must never be able to reach the merchant-companion
agent's growth tools, and vice versa -- these are disjoint scope sets
(core.types.Scope) enforced by mcp.tools.execute_tool, the same choke point
tested in tests/unit/test_mcp_tools_dispatch.py and tests/security/
test_cross_user_isolation.py. Offering a narrower tool list to the LLM
(agent/runtime.py's tool_names param) is a UX optimization only -- these
tests exercise the actual security boundary, execute_tool's scope check,
directly.
"""
from __future__ import annotations

from decimal import Decimal

import pytest
from agent_commerce.config import get_config
from agent_commerce.core.errors import ScopeError
from agent_commerce.core.types import Scope
from agent_commerce.mcp.tools import execute_tool


@pytest.mark.asyncio
async def test_shopper_scoped_grant_cannot_call_get_growth_insights(
    identity_factory, db_session, fake_shopify, fake_razorpay
):
    ctx = await identity_factory.build_context()  # default shopper scopes only
    assert Scope.ANALYTICS_READ not in ctx.scopes
    with pytest.raises(ScopeError):
        await execute_tool(
            db_session, shopify=fake_shopify, razorpay=fake_razorpay, config=get_config(), ctx=ctx,
            tool_name="get_growth_insights", raw_arguments={},
        )


@pytest.mark.asyncio
async def test_shopper_scoped_grant_cannot_call_launch_campaign(
    identity_factory, db_session, fake_shopify, fake_razorpay
):
    ctx = await identity_factory.build_context()
    assert Scope.CAMPAIGN_WRITE not in ctx.scopes
    with pytest.raises(ScopeError):
        await execute_tool(
            db_session, shopify=fake_shopify, razorpay=fake_razorpay, config=get_config(), ctx=ctx,
            tool_name="launch_campaign", raw_arguments={"campaign_id": "does-not-matter"},
        )


@pytest.mark.asyncio
async def test_shopper_scoped_grant_cannot_call_seed_synthetic_data(
    identity_factory, db_session, fake_shopify, fake_razorpay
):
    ctx = await identity_factory.build_context()
    assert Scope.DATA_SEED_WRITE not in ctx.scopes
    with pytest.raises(ScopeError):
        await execute_tool(
            db_session, shopify=fake_shopify, razorpay=fake_razorpay, config=get_config(), ctx=ctx,
            tool_name="seed_synthetic_data", raw_arguments={},
        )


@pytest.mark.asyncio
async def test_analytics_read_scope_alone_cannot_launch_campaign(
    identity_factory, db_session, fake_shopify, fake_razorpay
):
    """propose_campaign only needs ANALYTICS_READ; launch_campaign needs the
    separate, narrower CAMPAIGN_WRITE. A merchant-companion grant holding only
    the read scope can draft but never launch."""
    ctx = await identity_factory.build_context(scopes=[Scope.ANALYTICS_READ])
    with pytest.raises(ScopeError):
        await execute_tool(
            db_session, shopify=fake_shopify, razorpay=fake_razorpay, config=get_config(), ctx=ctx,
            tool_name="launch_campaign", raw_arguments={"campaign_id": "does-not-matter"},
        )


@pytest.mark.asyncio
async def test_campaign_write_scope_alone_cannot_seed_synthetic_data(
    identity_factory, db_session, fake_shopify, fake_razorpay
):
    """DATA_SEED_WRITE is deliberately its own scope, separate from
    CAMPAIGN_WRITE -- an admin can grant campaign launching without also
    granting the ability to mutate a real store's order/customer data."""
    ctx = await identity_factory.build_context(scopes=[Scope.ANALYTICS_READ, Scope.CAMPAIGN_WRITE])
    with pytest.raises(ScopeError):
        await execute_tool(
            db_session, shopify=fake_shopify, razorpay=fake_razorpay, config=get_config(), ctx=ctx,
            tool_name="seed_synthetic_data", raw_arguments={},
        )


@pytest.mark.asyncio
async def test_growth_scoped_grant_cannot_call_complete_checkout(
    identity_factory, db_session, fake_shopify, fake_razorpay
):
    """The reverse direction: a merchant-companion-only grant (no shopper
    scopes at all) must not be able to move money either."""
    ctx = await identity_factory.build_context(
        scopes=[Scope.ANALYTICS_READ, Scope.CAMPAIGN_WRITE, Scope.DATA_SEED_WRITE]
    )
    assert Scope.PAYMENT_REQUEST not in ctx.scopes
    with pytest.raises(ScopeError):
        await execute_tool(
            db_session, shopify=fake_shopify, razorpay=fake_razorpay, config=get_config(), ctx=ctx,
            tool_name="complete_checkout", raw_arguments={"checkout_id": "does-not-matter"},
        )


@pytest.mark.asyncio
async def test_growth_scoped_grant_can_read_insights(
    identity_factory, db_session, fake_shopify, fake_razorpay
):
    """Sanity check: the correctly-scoped grant is NOT denied -- proves the
    tests above are testing the scope boundary, not a broken tool."""
    ctx = await identity_factory.build_context(scopes=[Scope.ANALYTICS_READ])
    result = await execute_tool(
        db_session, shopify=fake_shopify, razorpay=fake_razorpay, config=get_config(), ctx=ctx,
        tool_name="get_growth_insights", raw_arguments={},
    )
    assert "current_period" in result
