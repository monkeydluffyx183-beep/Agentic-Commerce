"""End-to-end DB-backed tests for the two safety-critical scenarios in prompt.md:

  - s21/s30: stale-checkout / changed-price approval invalidation. A price
    change between approval and payment must invalidate the approval
    deterministically (checkout fingerprint mismatch), even though the
    approval itself was granted legitimately.
  - s29: payment failure. A failed Razorpay payment must never mark an order
    PAID, must never trigger Shopify order completion, must be audited, and
    must not block a subsequent retry.
"""
from __future__ import annotations

from datetime import UTC, datetime, timedelta
from decimal import Decimal

import pytest
from agent_commerce.commerce import cart as cart_svc
from agent_commerce.commerce import catalog as catalog_svc
from agent_commerce.commerce import checkout as checkout_svc
from agent_commerce.commerce.orders import get_order_for_checkout
from agent_commerce.config import get_config
from agent_commerce.core.errors import ApprovalInvalidatedError, ApprovalRequiredError
from agent_commerce.core.types import ApprovalStatus, CheckoutStatus, OrderStatus, PolicyDecision
from agent_commerce.mcp.tools import execute_tool
from agent_commerce.razorpay.payments import get_latest_payment_for_checkout
from agent_commerce.razorpay.reconciliation import apply_payment_state

from tests.fakes import make_product_dto


@pytest.mark.asyncio
async def test_stale_checkout_price_change_invalidates_approval(identity_factory, db_session, fake_shopify):
    """prompt.md s21/s30's exact scenario: product at 4999, user approves,
    price changes to 5499, payment attempt must be blocked with
    ApprovalInvalidatedError."""
    ctx = await identity_factory.build_context(
        policy_kwargs={
            "max_transaction_amount": Decimal("10000"),
            "daily_spend_limit": Decimal("20000"),
            "approval_threshold": Decimal("1000"),  # force REQUIRES_APPROVAL for 4999
        }
    )

    dto = make_product_dto(title="Denim Jacket", price=Decimal("4999"), category="clothing")
    fake_shopify.add_product(dto)
    product = await catalog_svc.upsert_product_projection(db_session, merchant_id=ctx.merchant_id, dto=dto)
    variant = product.variants[0]

    cart = await cart_svc.create_cart(db_session, ctx, lines=[{"variant_id": variant.id, "quantity": 1}])
    checkout = await checkout_svc.create_checkout(db_session, fake_shopify, get_config(), ctx, cart_id=cart.id)
    assert checkout.total_amount == Decimal("4999")

    policy_result = await checkout_svc.evaluate_and_maybe_require_approval(db_session, ctx, checkout=checkout)
    assert policy_result.decision == PolicyDecision.REQUIRES_APPROVAL
    assert checkout.status == CheckoutStatus.AWAITING_APPROVAL

    approval = await checkout_svc.create_approval_request(db_session, ctx, checkout=checkout, policy_result=policy_result)
    assert approval.checkout_fingerprint == checkout.fingerprint

    decided = await checkout_svc.decide_approval(db_session, ctx, approval_id=approval.id, approve=True)
    assert decided.status == ApprovalStatus.APPROVED
    assert checkout.status == CheckoutStatus.APPROVED

    # Before any price change, verify_approval_for_payment must pass cleanly.
    ok = await checkout_svc.verify_approval_for_payment(db_session, checkout=checkout)
    assert ok is not None
    assert ok.status == ApprovalStatus.APPROVED

    # The price changes server-side (e.g. merchant repriced the product).
    fake_shopify.set_variant_price(dto.variants[0].id, Decimal("5499"))
    refreshed = await checkout_svc.refresh_checkout(db_session, fake_shopify, ctx, checkout_id=checkout.id)
    assert refreshed.total_amount == Decimal("5499")
    assert refreshed.fingerprint != approval.checkout_fingerprint

    with pytest.raises(ApprovalInvalidatedError):
        await checkout_svc.verify_approval_for_payment(db_session, checkout=checkout)

    await db_session.refresh(approval)
    assert approval.status == ApprovalStatus.INVALIDATED


@pytest.mark.asyncio
async def test_stale_checkout_blocks_complete_checkout_via_mcp_tool(
    identity_factory, db_session, fake_shopify, fake_razorpay
):
    """Same scenario, but driven through the actual tool dispatcher an agent
    would call (complete_checkout), proving the block holds at that layer too."""
    ctx = await identity_factory.build_context(
        policy_kwargs={
            "max_transaction_amount": Decimal("10000"),
            "daily_spend_limit": Decimal("20000"),
            "approval_threshold": Decimal("1000"),
        }
    )

    dto = make_product_dto(title="Denim Jacket", price=Decimal("4999"), category="clothing")
    fake_shopify.add_product(dto)
    product = await catalog_svc.upsert_product_projection(db_session, merchant_id=ctx.merchant_id, dto=dto)
    variant = product.variants[0]

    cart = await cart_svc.create_cart(db_session, ctx, lines=[{"variant_id": variant.id, "quantity": 1}])
    checkout = await checkout_svc.create_checkout(db_session, fake_shopify, get_config(), ctx, cart_id=cart.id)
    policy_result = await checkout_svc.evaluate_and_maybe_require_approval(db_session, ctx, checkout=checkout)
    approval = await checkout_svc.create_approval_request(db_session, ctx, checkout=checkout, policy_result=policy_result)
    await checkout_svc.decide_approval(db_session, ctx, approval_id=approval.id, approve=True)

    fake_shopify.set_variant_price(dto.variants[0].id, Decimal("5499"))
    await checkout_svc.refresh_checkout(db_session, fake_shopify, ctx, checkout_id=checkout.id)

    with pytest.raises(ApprovalInvalidatedError):
        await execute_tool(
            db_session, shopify=fake_shopify, razorpay=fake_razorpay, config=get_config(), ctx=ctx,
            tool_name="complete_checkout", raw_arguments={"checkout_id": checkout.id},
        )

    # No Razorpay order should have been created for the blocked attempt.
    payment = await get_latest_payment_for_checkout(db_session, checkout_id=checkout.id)
    assert payment is None


@pytest.mark.asyncio
async def test_payment_failure_scenario(identity_factory, db_session, fake_shopify, fake_razorpay):
    """prompt.md s29: a Razorpay payment failure must preserve the failed
    payment, keep the order unpaid, not trigger Shopify order completion,
    create an audit event, and allow a safe retry."""
    ctx = await identity_factory.build_context()  # default policy: 999 well under threshold -> ALLOW

    dto = make_product_dto(title="Wireless Mouse", price=Decimal("999"), category="electronics")
    fake_shopify.add_product(dto)
    product = await catalog_svc.upsert_product_projection(db_session, merchant_id=ctx.merchant_id, dto=dto)
    variant = product.variants[0]

    cart = await cart_svc.create_cart(db_session, ctx, lines=[{"variant_id": variant.id, "quantity": 1}])
    checkout = await checkout_svc.create_checkout(db_session, fake_shopify, get_config(), ctx, cart_id=cart.id)
    policy_result = await checkout_svc.evaluate_and_maybe_require_approval(db_session, ctx, checkout=checkout)
    assert policy_result.decision == PolicyDecision.ALLOW
    assert checkout.status == CheckoutStatus.APPROVED

    # Attempt payment.
    result = await execute_tool(
        db_session, shopify=fake_shopify, razorpay=fake_razorpay, config=get_config(), ctx=ctx,
        tool_name="complete_checkout", raw_arguments={"checkout_id": checkout.id},
    )
    assert result["status"] == "payment_pending"
    assert checkout.status == CheckoutStatus.PAYMENT_PENDING

    payment = await get_latest_payment_for_checkout(db_session, checkout_id=checkout.id)
    order = await get_order_for_checkout(db_session, checkout_id=checkout.id)
    assert order.status == OrderStatus.PAYMENT_PENDING
    assert order.shopify_order_id is None  # no Shopify order completion yet

    # Simulate Razorpay TEST MODE payment failure.
    failed_dto = await fake_razorpay.simulate_payment(payment.razorpay_order_id, should_fail=True)
    assert failed_dto.status == "failed"
    await apply_payment_state(
        db_session, shopify=fake_shopify, payment=payment, dto=failed_dto, request_id=ctx.request_id, source="reconciliation"
    )

    await db_session.refresh(checkout)
    await db_session.refresh(order)
    await db_session.refresh(payment)

    # Preserve failed payment; keep order unpaid; never PAID.
    assert payment.status.value == "FAILED"
    assert checkout.status == CheckoutStatus.PAYMENT_FAILED
    assert order.status == OrderStatus.PAYMENT_FAILED
    assert order.status != OrderStatus.PAID

    # No Shopify order-completion was triggered by a failed payment.
    assert order.shopify_order_id is None
    assert len(fake_shopify._orders) == 0  # complete_draft_order was never called

    # Audit event created for the failure.
    from agent_commerce.audit.ledger import list_for_transaction

    events = await list_for_transaction(db_session, resource_id=checkout.id)
    failure_actions = {e.action for e in events if e.result == "failure"}
    assert "PAYMENT_FAILED" in failure_actions or "ORDER_PAYMENT_FAILED" in failure_actions

    # Retry is not blocked: a new complete_checkout call succeeds and creates a
    # fresh Razorpay order (never double-charging the earlier failed attempt).
    retry_result = await execute_tool(
        db_session, shopify=fake_shopify, razorpay=fake_razorpay, config=get_config(), ctx=ctx,
        tool_name="complete_checkout", raw_arguments={"checkout_id": checkout.id},
    )
    assert retry_result["status"] == "payment_pending"
    assert retry_result["razorpay_order_id"] != payment.razorpay_order_id

    retried_payment = await get_latest_payment_for_checkout(db_session, checkout_id=checkout.id)
    assert retried_payment.id != payment.id

    # Complete the retry successfully -- order should now transition to PAID.
    captured_dto = await fake_razorpay.simulate_payment(retried_payment.razorpay_order_id, should_fail=False)
    await apply_payment_state(
        db_session, shopify=fake_shopify, payment=retried_payment, dto=captured_dto, request_id=ctx.request_id, source="reconciliation"
    )
    await db_session.refresh(checkout)
    await db_session.refresh(order)
    assert checkout.status == CheckoutStatus.PAID
    assert order.status == OrderStatus.PAID
    assert order.shopify_order_id is not None


@pytest.mark.asyncio
async def test_expired_checkout_transitions_to_expired_and_blocks_payment(
    identity_factory, db_session, fake_shopify, fake_razorpay
):
    """prompt.md s20/s52: complete_checkout must not accept payment on a
    checkout whose TTL has passed. _h_complete_checkout must transition it to
    EXPIRED (not leave it APPROVED) and raise ApprovalRequiredError instead of
    creating a Razorpay order -- and that EXPIRED status must persist and be
    visible via get_checkout."""
    ctx = await identity_factory.build_context()  # default policy: 999 -> ALLOW

    dto = make_product_dto(title="Desk Lamp", price=Decimal("999"), category="electronics")
    fake_shopify.add_product(dto)
    product = await catalog_svc.upsert_product_projection(db_session, merchant_id=ctx.merchant_id, dto=dto)
    variant = product.variants[0]

    cart = await cart_svc.create_cart(db_session, ctx, lines=[{"variant_id": variant.id, "quantity": 1}])
    checkout = await checkout_svc.create_checkout(db_session, fake_shopify, get_config(), ctx, cart_id=cart.id)
    policy_result = await checkout_svc.evaluate_and_maybe_require_approval(db_session, ctx, checkout=checkout)
    assert policy_result.decision == PolicyDecision.ALLOW
    assert checkout.status == CheckoutStatus.APPROVED

    # Force the checkout into the past without waiting out the real TTL.
    checkout.expires_at = datetime.now(UTC) - timedelta(seconds=1)
    await db_session.flush()

    with pytest.raises(ApprovalRequiredError):
        await execute_tool(
            db_session, shopify=fake_shopify, razorpay=fake_razorpay, config=get_config(), ctx=ctx,
            tool_name="complete_checkout", raw_arguments={"checkout_id": checkout.id},
        )

    await db_session.refresh(checkout)
    assert checkout.status == CheckoutStatus.EXPIRED

    # No Razorpay order/payment was created for the expired attempt.
    payment = await get_latest_payment_for_checkout(db_session, checkout_id=checkout.id)
    assert payment is None

    # The EXPIRED status is durable and visible through get_checkout, not just
    # an in-memory artifact of the failed call.
    reread = await checkout_svc.get_checkout(db_session, ctx, checkout_id=checkout.id)
    assert reread.status == CheckoutStatus.EXPIRED

    # A second attempt against the same (still expired) checkout must fail the
    # same way -- not raise InvalidStateTransitionError from re-transitioning
    # EXPIRED -> EXPIRED, since _transition treats same-state as a no-op.
    with pytest.raises(ApprovalRequiredError):
        await execute_tool(
            db_session, shopify=fake_shopify, razorpay=fake_razorpay, config=get_config(), ctx=ctx,
            tool_name="complete_checkout", raw_arguments={"checkout_id": checkout.id},
        )
