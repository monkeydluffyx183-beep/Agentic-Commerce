"""Unit coverage for razorpay/webhooks.py's verify -> dedupe -> process ->
reconcile pipeline (prompt.md s28/s53), using tests/fakes.FakeRazorpayClient
so this runs with no real Razorpay credentials -- the credential-gated
tests/razorpay/test_razorpay_testmode.py exercises the identical code path
against the real signature-verification API, but that whole module skips
when RAZORPAY_KEY_ID/RAZORPAY_KEY_SECRET are absent, leaving webhook
dedup/verification otherwise untested in the fast/no-credential suite.
"""
from __future__ import annotations

import json
from decimal import Decimal

import pytest

from agent_commerce.commerce import cart as cart_svc
from agent_commerce.commerce import catalog as catalog_svc
from agent_commerce.commerce import checkout as checkout_svc
from agent_commerce.config import get_config
from agent_commerce.core.errors import WebhookVerificationError
from agent_commerce.core.types import CheckoutStatus, PaymentStatus, PolicyDecision
from agent_commerce.mcp.tools import execute_tool
from agent_commerce.razorpay.payments import get_payment
from agent_commerce.razorpay.webhooks import handle_razorpay_webhook
from agent_commerce.security.signatures import compute_hmac_sha256_hex
from tests.fakes import make_product_dto


def _captured_payload(*, order_id: str, payment_id: str, amount_minor: int) -> bytes:
    payload = {
        "entity": "event",
        "event": "payment.captured",
        "payload": {
            "payment": {
                "entity": {
                    "id": payment_id,
                    "order_id": order_id,
                    "status": "captured",
                    "amount": amount_minor,
                    "currency": "INR",
                    "method": "card",
                }
            }
        },
        "created_at": 1234567890,
    }
    return json.dumps(payload).encode("utf-8")


async def _create_approved_checkout(identity_factory, db_session, fake_shopify, *, price: Decimal):
    ctx = await identity_factory.build_context()  # default policy: well under threshold -> ALLOW
    dto = make_product_dto(title="Webhook Test Item", price=price, category="clothing")
    fake_shopify.add_product(dto)
    product = await catalog_svc.upsert_product_projection(db_session, merchant_id=ctx.merchant_id, dto=dto)
    variant = product.variants[0]

    cart = await cart_svc.create_cart(db_session, ctx, lines=[{"variant_id": variant.id, "quantity": 1}])
    checkout = await checkout_svc.create_checkout(db_session, fake_shopify, get_config(), ctx, cart_id=cart.id)
    policy_result = await checkout_svc.evaluate_and_maybe_require_approval(db_session, ctx, checkout=checkout)
    assert policy_result.decision == PolicyDecision.ALLOW
    return ctx, checkout


@pytest.mark.asyncio
async def test_verified_webhook_processes_and_captures_payment(
    identity_factory, db_session, fake_shopify, fake_razorpay
):
    ctx, checkout = await _create_approved_checkout(identity_factory, db_session, fake_shopify, price=Decimal("499"))

    result = await execute_tool(
        db_session, shopify=fake_shopify, razorpay=fake_razorpay, config=get_config(), ctx=ctx,
        tool_name="complete_checkout", raw_arguments={"checkout_id": checkout.id},
    )
    razorpay_order_id = result["razorpay_order_id"]
    payment_id = result["payment_id"]

    body = _captured_payload(order_id=razorpay_order_id, payment_id="pay_fakewebhook001", amount_minor=49900)
    signature = compute_hmac_sha256_hex(fake_razorpay.webhook_secret, body)

    outcome = await handle_razorpay_webhook(
        db_session, fake_razorpay, fake_shopify, body=body, signature=signature, request_id="req-webhook-1"
    )
    assert outcome["status"] == "processed"
    assert outcome["new_status"] == "CAPTURED"

    payment = await get_payment(db_session, payment_id)
    assert payment.status == PaymentStatus.CAPTURED
    assert payment.razorpay_payment_id == "pay_fakewebhook001"

    await db_session.refresh(checkout)
    assert checkout.status == CheckoutStatus.PAID


@pytest.mark.asyncio
async def test_duplicate_webhook_delivery_is_ignored_not_reapplied(
    identity_factory, db_session, fake_shopify, fake_razorpay
):
    """prompt.md s10/s28/s53: a webhook redelivered with the identical body
    (Razorpay's own retry behavior) must be a no-op the second time -- never a
    second CAPTURED transition, never a duplicate audit event."""
    ctx, checkout = await _create_approved_checkout(identity_factory, db_session, fake_shopify, price=Decimal("499"))

    result = await execute_tool(
        db_session, shopify=fake_shopify, razorpay=fake_razorpay, config=get_config(), ctx=ctx,
        tool_name="complete_checkout", raw_arguments={"checkout_id": checkout.id},
    )
    razorpay_order_id = result["razorpay_order_id"]
    payment_id = result["payment_id"]

    body = _captured_payload(order_id=razorpay_order_id, payment_id="pay_fakewebhook002", amount_minor=49900)
    signature = compute_hmac_sha256_hex(fake_razorpay.webhook_secret, body)

    first = await handle_razorpay_webhook(
        db_session, fake_razorpay, fake_shopify, body=body, signature=signature, request_id="req-webhook-2a"
    )
    assert first["status"] == "processed"

    second = await handle_razorpay_webhook(
        db_session, fake_razorpay, fake_shopify, body=body, signature=signature, request_id="req-webhook-2b"
    )
    assert second["status"] == "duplicate_ignored"

    payment = await get_payment(db_session, payment_id)
    assert payment.status == PaymentStatus.CAPTURED  # still exactly captured, not double-processed

    from agent_commerce.audit.ledger import list_for_transaction

    events = await list_for_transaction(db_session, resource_id=checkout.id)
    captured_events = [e for e in events if e.action == "PAYMENT_CAPTURED"]
    assert len(captured_events) == 1, "duplicate webhook delivery must not write a second PAYMENT_CAPTURED event"


@pytest.mark.asyncio
async def test_invalid_signature_rejected(identity_factory, db_session, fake_shopify, fake_razorpay):
    """A forged/incorrect signature must be rejected before any dedup/processing
    logic runs -- proven here by using the wrong secret to sign."""
    ctx, checkout = await _create_approved_checkout(identity_factory, db_session, fake_shopify, price=Decimal("499"))

    result = await execute_tool(
        db_session, shopify=fake_shopify, razorpay=fake_razorpay, config=get_config(), ctx=ctx,
        tool_name="complete_checkout", raw_arguments={"checkout_id": checkout.id},
    )
    razorpay_order_id = result["razorpay_order_id"]

    body = _captured_payload(order_id=razorpay_order_id, payment_id="pay_fakewebhook003", amount_minor=49900)
    forged_signature = compute_hmac_sha256_hex("wrong-secret", body)

    with pytest.raises(WebhookVerificationError):
        await handle_razorpay_webhook(
            db_session, fake_razorpay, fake_shopify, body=body, signature=forged_signature, request_id="req-webhook-3"
        )

    payment = await get_payment(db_session, result["payment_id"])
    assert payment.status == PaymentStatus.PENDING  # unaffected by the rejected webhook


@pytest.mark.asyncio
async def test_missing_signature_rejected(identity_factory, db_session, fake_shopify, fake_razorpay):
    ctx, checkout = await _create_approved_checkout(identity_factory, db_session, fake_shopify, price=Decimal("499"))
    result = await execute_tool(
        db_session, shopify=fake_shopify, razorpay=fake_razorpay, config=get_config(), ctx=ctx,
        tool_name="complete_checkout", raw_arguments={"checkout_id": checkout.id},
    )
    body = _captured_payload(order_id=result["razorpay_order_id"], payment_id="pay_fakewebhook004", amount_minor=49900)

    with pytest.raises(WebhookVerificationError):
        await handle_razorpay_webhook(
            db_session, fake_razorpay, fake_shopify, body=body, signature=None, request_id="req-webhook-4"
        )
