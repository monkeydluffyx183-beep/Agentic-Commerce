"""Regression tests for `next_step` on every checkout read.

The bug these lock down: `next_step` used to be set ONLY in the
create_checkout response, computed from the policy decision at creation
time. `_serialize_checkout` (used by get_checkout/refresh_checkout) omitted
it entirely. So after a REQUIRES_APPROVAL checkout was approved from the
dashboard, the checkout genuinely was APPROVED and complete_checkout would
have succeeded -- but every later read came back with no next_step, the
chat UI had nothing to render a pay button from, and the purchase flow
dead-ended after approval with no way to reach Razorpay.

`next_step` is now derived from the checkout's stored status
(mcp/tools.py:_next_step_for), so any read reflects what is actually
possible right now.
"""
from __future__ import annotations

from decimal import Decimal

import pytest
from agent_commerce.commerce import cart as cart_svc
from agent_commerce.commerce import catalog as catalog_svc
from agent_commerce.commerce import checkout as checkout_svc
from agent_commerce.config import get_config
from agent_commerce.core.types import ApprovalStatus, CheckoutStatus, PolicyDecision
from agent_commerce.mcp.tools import _next_step_for, execute_tool

from tests.fakes import make_product_dto


async def _checkout_needing_approval(identity_factory, db_session, fake_shopify):
    """A checkout whose amount trips the approval threshold, so policy
    returns REQUIRES_APPROVAL and it lands in AWAITING_APPROVAL."""
    ctx = await identity_factory.build_context(
        policy_kwargs={
            "max_transaction_amount": Decimal("10000"),
            "daily_spend_limit": Decimal("20000"),
            "approval_threshold": Decimal("1000"),  # 4999 will require approval
        }
    )
    dto = make_product_dto(title="Denim Jacket", price=Decimal("4999"), category="clothing")
    fake_shopify.add_product(dto)
    product = await catalog_svc.upsert_product_projection(db_session, merchant_id=ctx.merchant_id, dto=dto)
    variant = product.variants[0]
    cart = await cart_svc.create_cart(db_session, ctx, lines=[{"variant_id": variant.id, "quantity": 1}])
    checkout = await checkout_svc.create_checkout(db_session, fake_shopify, get_config(), ctx, cart_id=cart.id)
    return ctx, checkout


@pytest.mark.asyncio
async def test_next_step_survives_approval_the_whole_way_to_payment(
    identity_factory, db_session, fake_shopify, fake_razorpay
):
    """The exact reported bug, end to end: after approval, a fresh
    get_checkout must offer complete_checkout -- otherwise the chat UI can
    never show a pay button and the flow dead-ends."""
    ctx, checkout = await _checkout_needing_approval(identity_factory, db_session, fake_shopify)

    policy_result = await checkout_svc.evaluate_and_maybe_require_approval(db_session, ctx, checkout=checkout)
    assert policy_result.decision == PolicyDecision.REQUIRES_APPROVAL
    assert checkout.status == CheckoutStatus.AWAITING_APPROVAL

    # Awaiting approval: the caller's next move is to request approval.
    read = await execute_tool(
        db_session, shopify=fake_shopify, razorpay=fake_razorpay, config=get_config(), ctx=ctx,
        tool_name="get_checkout", raw_arguments={"checkout_id": checkout.id},
    )
    assert read["next_step"] == "request_purchase_approval"

    approval = await checkout_svc.create_approval_request(
        db_session, ctx, checkout=checkout, policy_result=policy_result
    )
    decided = await checkout_svc.decide_approval(db_session, ctx, approval_id=approval.id, approve=True)
    assert decided.status == ApprovalStatus.APPROVED
    assert checkout.status == CheckoutStatus.APPROVED

    # THE REGRESSION: a fresh read after approval must now offer payment.
    read_after = await execute_tool(
        db_session, shopify=fake_shopify, razorpay=fake_razorpay, config=get_config(), ctx=ctx,
        tool_name="get_checkout", raw_arguments={"checkout_id": checkout.id},
    )
    assert read_after["status"] == CheckoutStatus.APPROVED.value
    assert read_after["next_step"] == "complete_checkout"

    # And the step it points at genuinely works -- next_step is not a lie.
    paid = await execute_tool(
        db_session, shopify=fake_shopify, razorpay=fake_razorpay, config=get_config(), ctx=ctx,
        tool_name="complete_checkout", raw_arguments={"checkout_id": checkout.id},
    )
    assert paid["status"] == "payment_pending"
    assert paid["razorpay_order_id"]


@pytest.mark.asyncio
async def test_refresh_checkout_also_carries_next_step(
    identity_factory, db_session, fake_shopify, fake_razorpay
):
    """refresh_checkout shares _serialize_checkout, so it must expose
    next_step too -- the UI refreshes a checkout to re-check the price and
    would otherwise lose the pay button on that path."""
    ctx, checkout = await _checkout_needing_approval(identity_factory, db_session, fake_shopify)
    policy_result = await checkout_svc.evaluate_and_maybe_require_approval(db_session, ctx, checkout=checkout)
    approval = await checkout_svc.create_approval_request(
        db_session, ctx, checkout=checkout, policy_result=policy_result
    )
    await checkout_svc.decide_approval(db_session, ctx, approval_id=approval.id, approve=True)

    refreshed = await execute_tool(
        db_session, shopify=fake_shopify, razorpay=fake_razorpay, config=get_config(), ctx=ctx,
        tool_name="refresh_checkout", raw_arguments={"checkout_id": checkout.id},
    )
    assert refreshed["next_step"] == "complete_checkout"


@pytest.mark.asyncio
async def test_create_checkout_next_step_agrees_with_a_later_read(
    identity_factory, db_session, fake_shopify, fake_razorpay
):
    """create_checkout's next_step and a subsequent get_checkout's must not
    disagree -- they now come from the same derivation, so an auto-approved
    (ALLOW) checkout says complete_checkout in both places."""
    ctx = await identity_factory.build_context()  # default policy allows 999
    dto = make_product_dto(title="Black Hoodie", price=Decimal("999"), category="clothing")
    fake_shopify.add_product(dto)
    product = await catalog_svc.upsert_product_projection(db_session, merchant_id=ctx.merchant_id, dto=dto)
    cart = await cart_svc.create_cart(
        db_session, ctx, lines=[{"variant_id": product.variants[0].id, "quantity": 1}]
    )

    created = await execute_tool(
        db_session, shopify=fake_shopify, razorpay=fake_razorpay, config=get_config(), ctx=ctx,
        tool_name="create_checkout", raw_arguments={"cart_id": cart.id},
    )
    assert created["next_step"] == "complete_checkout"

    read = await execute_tool(
        db_session, shopify=fake_shopify, razorpay=fake_razorpay, config=get_config(), ctx=ctx,
        tool_name="get_checkout", raw_arguments={"checkout_id": created["checkout_id"]},
    )
    assert read["next_step"] == created["next_step"]


@pytest.mark.asyncio
async def test_next_step_is_none_for_statuses_with_nothing_to_do(identity_factory, db_session, fake_shopify):
    """A denied (still CREATED), already-paying, paid, expired or cancelled
    checkout offers no next step -- the UI must not render a pay button for
    any of them."""
    ctx, checkout = await _checkout_needing_approval(identity_factory, db_session, fake_shopify)

    for status in (
        CheckoutStatus.CREATED,          # policy DENIED it
        CheckoutStatus.PAYMENT_PENDING,  # already in flight
        CheckoutStatus.PAID,
        CheckoutStatus.EXPIRED,
        CheckoutStatus.CANCELLED,
    ):
        checkout.status = status
        assert _next_step_for(checkout) is None, f"{status.value} should offer no next step"

    # And the two that DO offer something, for contrast.
    checkout.status = CheckoutStatus.AWAITING_APPROVAL
    assert _next_step_for(checkout) == "request_purchase_approval"
    checkout.status = CheckoutStatus.APPROVED
    assert _next_step_for(checkout) == "complete_checkout"
    # A failed payment is retryable (prompt.md s29), so it offers payment again.
    checkout.status = CheckoutStatus.PAYMENT_FAILED
    assert _next_step_for(checkout) == "complete_checkout"


@pytest.mark.asyncio
async def test_awaiting_approval_before_request_reports_no_pending_approval(
    identity_factory, db_session, fake_shopify, fake_razorpay
):
    """The stranded-flow bug: create_checkout moves a checkout to
    AWAITING_APPROVAL as soon as policy says REQUIRES_APPROVAL -- BEFORE
    request_purchase_approval has created the Approval row. Both states share
    the same checkout status, so `pending_approval_id` is what tells them
    apart. Keying the UI off status alone hid the button that creates the
    approval, leaving the purchase unable to progress at all.
    """
    ctx, checkout = await _checkout_needing_approval(identity_factory, db_session, fake_shopify)
    await checkout_svc.evaluate_and_maybe_require_approval(db_session, ctx, checkout=checkout)
    assert checkout.status == CheckoutStatus.AWAITING_APPROVAL

    read = await execute_tool(
        db_session, shopify=fake_shopify, razorpay=fake_razorpay, config=get_config(), ctx=ctx,
        tool_name="get_checkout", raw_arguments={"checkout_id": checkout.id},
    )
    # Status says "awaiting", but no approval exists yet -> the caller must
    # still request one, and the UI must keep offering that action.
    assert read["status"] == CheckoutStatus.AWAITING_APPROVAL.value
    assert read["next_step"] == "request_purchase_approval"
    assert read["pending_approval_id"] is None


@pytest.mark.asyncio
async def test_pending_approval_id_appears_once_approval_is_requested(
    identity_factory, db_session, fake_shopify, fake_razorpay
):
    """After request_purchase_approval, the same checkout reports a pending
    approval id -- that is the signal that a human now has to decide, and the
    only point at which the UI should stop offering "Request approval"."""
    ctx, checkout = await _checkout_needing_approval(identity_factory, db_session, fake_shopify)
    await checkout_svc.evaluate_and_maybe_require_approval(db_session, ctx, checkout=checkout)

    requested = await execute_tool(
        db_session, shopify=fake_shopify, razorpay=fake_razorpay, config=get_config(), ctx=ctx,
        tool_name="request_purchase_approval", raw_arguments={"checkout_id": checkout.id},
    )
    approval_id = requested["approval_id"]
    assert approval_id

    read = await execute_tool(
        db_session, shopify=fake_shopify, razorpay=fake_razorpay, config=get_config(), ctx=ctx,
        tool_name="get_checkout", raw_arguments={"checkout_id": checkout.id},
    )
    assert read["pending_approval_id"] == approval_id


@pytest.mark.asyncio
async def test_pending_approval_id_clears_once_decided(
    identity_factory, db_session, fake_shopify, fake_razorpay
):
    """Once approved, nothing is pending any more and the card must move on to
    payment rather than keep waiting."""
    ctx, checkout = await _checkout_needing_approval(identity_factory, db_session, fake_shopify)
    policy_result = await checkout_svc.evaluate_and_maybe_require_approval(
        db_session, ctx, checkout=checkout
    )
    approval = await checkout_svc.create_approval_request(
        db_session, ctx, checkout=checkout, policy_result=policy_result
    )
    await checkout_svc.decide_approval(db_session, ctx, approval_id=approval.id, approve=True)

    read = await execute_tool(
        db_session, shopify=fake_shopify, razorpay=fake_razorpay, config=get_config(), ctx=ctx,
        tool_name="get_checkout", raw_arguments={"checkout_id": checkout.id},
    )
    assert read["pending_approval_id"] is None
    assert read["next_step"] == "complete_checkout"
