"""Security boundaries around the MCP approval tools.

`Scope.APPROVAL_DECIDE` lets an external MCP client (Claude, ChatGPT)
approve its own pending purchase instead of using the dashboard. That is a
deliberate, opt-in weakening of the two-party gate, so these tests pin down
exactly what it does and does not permit:

  - it is never in a default grant, and the customer-assignment route
    refuses it outright;
  - approval:read alone can look but not decide;
  - ownership still holds -- no agent can approve another user's purchase;
  - the stale-fingerprint invalidation still fires on the MCP path, so
    self-approval cannot rescue a checkout whose price moved.
"""
from __future__ import annotations

from decimal import Decimal

import pytest
from agent_commerce.commerce import cart as cart_svc
from agent_commerce.commerce import catalog as catalog_svc
from agent_commerce.commerce import checkout as checkout_svc
from agent_commerce.config import get_config
from agent_commerce.core.errors import ApprovalInvalidatedError, OwnershipError, ScopeError
from agent_commerce.core.types import ApprovalStatus, CheckoutStatus, PolicyDecision, Scope
from agent_commerce.mcp.tools import execute_tool

from tests.fakes import make_product_dto

_SHOPPER_SCOPES = [
    Scope.CATALOG_READ,
    Scope.INVENTORY_READ,
    Scope.CART_READ,
    Scope.CART_WRITE,
    Scope.CHECKOUT_CREATE,
    Scope.PAYMENT_REQUEST,
    Scope.ORDERS_READ,
    Scope.PROFILE_READ,
]


async def _pending_approval(identity_factory, db_session, fake_shopify, *, scopes=None):
    """Build a checkout that trips the approval threshold and return
    (ctx, checkout, approval) with the approval still PENDING."""
    ctx = await identity_factory.build_context(
        scopes=scopes if scopes is not None else _SHOPPER_SCOPES,
        policy_kwargs={
            "max_transaction_amount": Decimal("10000"),
            "daily_spend_limit": Decimal("20000"),
            "approval_threshold": Decimal("1000"),
        },
    )
    dto = make_product_dto(title="Denim Jacket", price=Decimal("4999"), category="clothing")
    fake_shopify.add_product(dto)
    product = await catalog_svc.upsert_product_projection(db_session, merchant_id=ctx.merchant_id, dto=dto)
    cart = await cart_svc.create_cart(
        db_session, ctx, lines=[{"variant_id": product.variants[0].id, "quantity": 1}]
    )
    checkout = await checkout_svc.create_checkout(db_session, fake_shopify, get_config(), ctx, cart_id=cart.id)
    policy_result = await checkout_svc.evaluate_and_maybe_require_approval(db_session, ctx, checkout=checkout)
    assert policy_result.decision == PolicyDecision.REQUIRES_APPROVAL
    approval = await checkout_svc.create_approval_request(
        db_session, ctx, checkout=checkout, policy_result=policy_result
    )
    return ctx, checkout, approval, dto


@pytest.mark.asyncio
async def test_default_shopper_scopes_exclude_both_approval_scopes():
    """The scope set the assign-customer route hands out must not include
    either approval scope -- a customer's agent can request approval but never
    read or decide the queue."""
    from api.app.routes.agents import _CUSTOMER_SCOPES

    assert Scope.APPROVAL_DECIDE not in _CUSTOMER_SCOPES
    assert Scope.APPROVAL_READ not in _CUSTOMER_SCOPES


@pytest.mark.asyncio
async def test_shopper_grant_cannot_decide_its_own_approval(
    identity_factory, db_session, fake_shopify, fake_razorpay
):
    """The default case: without APPROVAL_DECIDE, the agent that created the
    purchase cannot approve it, so the dashboard remains the only path."""
    ctx, _checkout, approval, _dto = await _pending_approval(identity_factory, db_session, fake_shopify)
    with pytest.raises(ScopeError):
        await execute_tool(
            db_session, shopify=fake_shopify, razorpay=fake_razorpay, config=get_config(), ctx=ctx,
            tool_name="decide_approval",
            raw_arguments={"approval_id": approval.id, "approve": True},
        )
    await db_session.refresh(approval)
    assert approval.status == ApprovalStatus.PENDING


@pytest.mark.asyncio
async def test_shopper_grant_cannot_even_list_approvals(
    identity_factory, db_session, fake_shopify, fake_razorpay
):
    ctx, _checkout, _approval, _dto = await _pending_approval(identity_factory, db_session, fake_shopify)
    with pytest.raises(ScopeError):
        await execute_tool(
            db_session, shopify=fake_shopify, razorpay=fake_razorpay, config=get_config(), ctx=ctx,
            tool_name="list_approvals", raw_arguments={},
        )


@pytest.mark.asyncio
async def test_approval_read_can_list_but_not_decide(
    identity_factory, db_session, fake_shopify, fake_razorpay
):
    """approval:read is the safe half -- it must not imply the ability to
    decide, otherwise granting visibility would silently grant authority."""
    ctx, _checkout, approval, _dto = await _pending_approval(
        identity_factory, db_session, fake_shopify, scopes=[*_SHOPPER_SCOPES, Scope.APPROVAL_READ]
    )

    listed = await execute_tool(
        db_session, shopify=fake_shopify, razorpay=fake_razorpay, config=get_config(), ctx=ctx,
        tool_name="list_approvals", raw_arguments={"status": "PENDING"},
    )
    assert [a["approval_id"] for a in listed["approvals"]] == [approval.id]

    with pytest.raises(ScopeError):
        await execute_tool(
            db_session, shopify=fake_shopify, razorpay=fake_razorpay, config=get_config(), ctx=ctx,
            tool_name="decide_approval",
            raw_arguments={"approval_id": approval.id, "approve": True},
        )


@pytest.mark.asyncio
async def test_approval_decide_scope_unblocks_payment(
    identity_factory, db_session, fake_shopify, fake_razorpay
):
    """The opt-in path working as designed: with APPROVAL_DECIDE the client
    approves in-chat and complete_checkout becomes available."""
    ctx, checkout, approval, _dto = await _pending_approval(
        identity_factory, db_session, fake_shopify,
        scopes=[*_SHOPPER_SCOPES, Scope.APPROVAL_READ, Scope.APPROVAL_DECIDE],
    )

    decided = await execute_tool(
        db_session, shopify=fake_shopify, razorpay=fake_razorpay, config=get_config(), ctx=ctx,
        tool_name="decide_approval", raw_arguments={"approval_id": approval.id, "approve": True},
    )
    assert decided["status"] == "approved"
    assert decided["next_step"] == "complete_checkout"

    await db_session.refresh(checkout)
    assert checkout.status == CheckoutStatus.APPROVED

    paid = await execute_tool(
        db_session, shopify=fake_shopify, razorpay=fake_razorpay, config=get_config(), ctx=ctx,
        tool_name="complete_checkout", raw_arguments={"checkout_id": checkout.id},
    )
    assert paid["status"] == "payment_pending"


@pytest.mark.asyncio
async def test_mcp_approval_is_audited_with_source_mcp(
    identity_factory, db_session, fake_shopify, fake_razorpay
):
    """A self-approval must stay distinguishable from a human dashboard
    decision in the ledger -- that distinction is the only remaining signal
    that the two-party gate was bypassed."""
    from sqlalchemy import select

    from agent_commerce.audit import events as audit_events
    from agent_commerce.db.models import AuditEvent

    ctx, _checkout, approval, _dto = await _pending_approval(
        identity_factory, db_session, fake_shopify,
        scopes=[*_SHOPPER_SCOPES, Scope.APPROVAL_DECIDE],
    )
    await execute_tool(
        db_session, shopify=fake_shopify, razorpay=fake_razorpay, config=get_config(), ctx=ctx,
        tool_name="decide_approval", raw_arguments={"approval_id": approval.id, "approve": True},
    )

    row = await db_session.scalar(
        select(AuditEvent).where(
            AuditEvent.approval_id == approval.id,
            AuditEvent.action == audit_events.USER_APPROVED,
        )
    )
    assert row is not None
    assert row.source == "mcp", "an MCP-sourced approval must not look like a dashboard one"


@pytest.mark.asyncio
async def test_cannot_decide_another_users_approval(
    identity_factory, db_session, fake_shopify, fake_razorpay
):
    """APPROVAL_DECIDE authorizes deciding your OWN approvals only. Ownership
    is unchanged by the new scope."""
    _ctx_a, _checkout_a, approval_a, _dto = await _pending_approval(
        identity_factory, db_session, fake_shopify
    )
    ctx_b = await identity_factory.build_context(
        scopes=[*_SHOPPER_SCOPES, Scope.APPROVAL_READ, Scope.APPROVAL_DECIDE]
    )

    with pytest.raises(OwnershipError):
        await execute_tool(
            db_session, shopify=fake_shopify, razorpay=fake_razorpay, config=get_config(), ctx=ctx_b,
            tool_name="decide_approval",
            raw_arguments={"approval_id": approval_a.id, "approve": True},
        )


@pytest.mark.asyncio
async def test_list_approvals_never_shows_another_users_approvals(
    identity_factory, db_session, fake_shopify, fake_razorpay
):
    _ctx_a, _c, approval_a, _dto = await _pending_approval(identity_factory, db_session, fake_shopify)
    ctx_b = await identity_factory.build_context(scopes=[*_SHOPPER_SCOPES, Scope.APPROVAL_READ])

    listed = await execute_tool(
        db_session, shopify=fake_shopify, razorpay=fake_razorpay, config=get_config(), ctx=ctx_b,
        tool_name="list_approvals", raw_arguments={},
    )
    ids = [a["approval_id"] for a in listed["approvals"]]
    assert approval_a.id not in ids


@pytest.mark.asyncio
async def test_self_approval_cannot_rescue_a_changed_price(
    identity_factory, db_session, fake_shopify, fake_razorpay
):
    """The fingerprint check is the guarantee that survives even full
    self-approval: if the price moved after the approval was requested,
    deciding it via MCP still fails."""
    ctx, checkout, approval, dto = await _pending_approval(
        identity_factory, db_session, fake_shopify,
        scopes=[*_SHOPPER_SCOPES, Scope.APPROVAL_DECIDE],
    )

    fake_shopify.set_variant_price(dto.variants[0].id, Decimal("5499"))
    refreshed = await checkout_svc.refresh_checkout(db_session, fake_shopify, ctx, checkout_id=checkout.id)
    assert refreshed.fingerprint != approval.checkout_fingerprint

    with pytest.raises(ApprovalInvalidatedError):
        await execute_tool(
            db_session, shopify=fake_shopify, razorpay=fake_razorpay, config=get_config(), ctx=ctx,
            tool_name="decide_approval",
            raw_arguments={"approval_id": approval.id, "approve": True},
        )


@pytest.mark.asyncio
async def test_get_policy_reports_real_configured_limits(
    identity_factory, db_session, fake_shopify, fake_razorpay
):
    """get_policy exists so an agent can explain a block using real numbers
    rather than inventing them."""
    ctx = await identity_factory.build_context(
        scopes=[*_SHOPPER_SCOPES, Scope.APPROVAL_READ],
        policy_kwargs={
            "max_transaction_amount": Decimal("7500"),
            "daily_spend_limit": Decimal("18000"),
            "approval_threshold": Decimal("1250"),
        },
    )
    policy = await execute_tool(
        db_session, shopify=fake_shopify, razorpay=fake_razorpay, config=get_config(), ctx=ctx,
        tool_name="get_policy", raw_arguments={},
    )
    assert policy["max_transaction_amount"] == "7500.00"
    assert policy["daily_spend_limit"] == "18000.00"
    assert policy["approval_threshold"] == "1250.00"
    assert policy["policy_version"] == 1


@pytest.mark.asyncio
async def test_get_policy_requires_approval_read_scope(
    identity_factory, db_session, fake_shopify, fake_razorpay
):
    ctx = await identity_factory.build_context(scopes=_SHOPPER_SCOPES)
    with pytest.raises(ScopeError):
        await execute_tool(
            db_session, shopify=fake_shopify, razorpay=fake_razorpay, config=get_config(), ctx=ctx,
            tool_name="get_policy", raw_arguments={},
        )
