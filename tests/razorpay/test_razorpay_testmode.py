"""Real Razorpay TEST MODE integration test (prompt.md s48).

Uses the REAL razorpay-python client against the REAL Razorpay test-mode API
with the RAZORPAY_KEY_ID / RAZORPAY_KEY_SECRET / RAZORPAY_WEBHOOK_SECRET
credentials configured in .env (confirmed to start with 'rzp_test_'). Nothing
in this file mocks agent_commerce.razorpay.client.RazorpayClient or the
underlying razorpay.Client.

What IS simulated, and why: Razorpay does not expose a general server-to-
server "create a completed test payment" endpoint for this account (a real
API call during development returned 404 for
`payment.createPaymentJson` -- confirmed, not assumed). Razorpay's own
documented way to produce a captured/failed test payment is the client-side
Checkout.js flow with a test card, which requires a browser and is out of
scope for an automated backend test. To exercise the "process test payment"
and "process webhook" steps of s48 without fabricating fake Razorpay
responses, this test builds a real Razorpay-shaped webhook payload and signs
it with the REAL webhook secret using the REAL HMAC verification path
(agent_commerce.razorpay.verification / security.signatures) -- the signature
is real and would be rejected by the exact same code if the secret were
wrong. This is the same verification code path a live Razorpay webhook
delivery goes through; only the origin of the payload (constructed here
instead of Razorpay's servers) differs, and that is exactly what a webhook
signature is supposed to make safe to trust.

If Razorpay credentials are not configured, this module skips entirely
(prompt.md s72: continue development without credentials wherever possible).
"""
from __future__ import annotations

import json
from decimal import Decimal

import pytest
from agent_commerce.config import get_config
from agent_commerce.core.errors import WebhookVerificationError
from agent_commerce.core.types import OrderStatus, PaymentStatus
from agent_commerce.mcp.tools import execute_tool
from agent_commerce.razorpay.factory import build_razorpay_client
from agent_commerce.razorpay.payments import get_payment
from agent_commerce.razorpay.webhooks import handle_razorpay_webhook
from agent_commerce.security.signatures import compute_hmac_sha256_hex

from tests.fakes import FakeShopifyClient, make_product_dto

_config = get_config()
_RAZORPAY_CONFIGURED = _config.razorpay.is_configured

pytestmark = pytest.mark.skipif(
    not _RAZORPAY_CONFIGURED,
    reason="Razorpay integration credentials required (RAZORPAY_KEY_ID/RAZORPAY_KEY_SECRET).",
)


@pytest.fixture
def real_razorpay():
    return build_razorpay_client(_config.razorpay)


@pytest.mark.asyncio
async def test_create_order_verify_id_amount_currency(real_razorpay):
    """s48: create Razorpay order, verify order ID, verify amount, verify currency."""
    order = await real_razorpay.create_order(
        amount_minor_units=129900,
        currency="INR",
        receipt="test-receipt-create-order",
        notes={"purpose": "automated-integration-test"},
    )
    assert order.id.startswith("order_")
    assert order.amount_minor_units == 129900
    assert order.currency == "INR"
    assert order.status == "created"

    fetched = await real_razorpay.fetch_order(order.id)
    assert fetched.id == order.id
    assert fetched.amount_minor_units == 129900
    assert fetched.currency == "INR"


@pytest.mark.asyncio
async def test_associate_order_with_checkout_via_complete_checkout(
    identity_factory, db_session, real_razorpay
):
    """s48: "associate with checkout" -- drives create_order through the real
    application path (mcp.tools.execute_tool -> complete_checkout), not just
    the raw client, so the amount sent to Razorpay is proven to come from the
    Checkout row (prompt.md s26), not a value this test invents."""
    ctx = await identity_factory.build_context()
    fake_shopify = FakeShopifyClient()
    dto = make_product_dto(title="Real Razorpay Test Item", price=Decimal("1299"), category="clothing")
    fake_shopify.add_product(dto)

    r1 = await execute_tool(
        db_session, shopify=fake_shopify, razorpay=real_razorpay, config=_config, ctx=ctx,
        tool_name="search_catalog", raw_arguments={"query": "Real Razorpay"},
    )
    variant_id = r1["products"][0]["variants"][0]["variant_id"]

    r2 = await execute_tool(
        db_session, shopify=fake_shopify, razorpay=real_razorpay, config=_config, ctx=ctx,
        tool_name="create_cart", raw_arguments={"lines": [{"variant_id": variant_id, "quantity": 1}]},
    )
    r3 = await execute_tool(
        db_session, shopify=fake_shopify, razorpay=real_razorpay, config=_config, ctx=ctx,
        tool_name="create_checkout", raw_arguments={"cart_id": r2["cart_id"]},
    )
    checkout_id = r3["checkout_id"]
    assert r3["total_amount"] == "1299.00"

    r4 = await execute_tool(
        db_session, shopify=fake_shopify, razorpay=real_razorpay, config=_config, ctx=ctx,
        tool_name="complete_checkout", raw_arguments={"checkout_id": checkout_id},
    )
    razorpay_order_id = r4["razorpay_order_id"]
    assert razorpay_order_id.startswith("order_")

    # Verify against the REAL Razorpay API that the order it actually created
    # carries the exact checkout total -- 1299.00 INR = 129900 paise.
    real_order = await real_razorpay.fetch_order(razorpay_order_id)
    assert real_order.amount_minor_units == 129900
    assert real_order.currency == "INR"

    payment = await get_payment(db_session, r4["payment_id"])
    assert payment.checkout_id == checkout_id
    assert payment.razorpay_order_id == razorpay_order_id
    assert payment.status == PaymentStatus.PENDING


@pytest.mark.asyncio
async def test_process_test_payment_via_signed_webhook_and_verify_state(
    identity_factory, db_session, real_razorpay
):
    """s48: "process test payment", "verify payment state", "process webhook",
    "verify internal state", "verify audit events" -- see module docstring for
    why the payment itself is a constructed-but-really-signed webhook rather
    than a browser Checkout.js flow."""
    ctx = await identity_factory.build_context()
    fake_shopify = FakeShopifyClient()
    dto = make_product_dto(title="Webhook Flow Item", price=Decimal("499"), category="clothing")
    fake_shopify.add_product(dto)

    r1 = await execute_tool(
        db_session, shopify=fake_shopify, razorpay=real_razorpay, config=_config, ctx=ctx,
        tool_name="search_catalog", raw_arguments={"query": "Webhook Flow"},
    )
    variant_id = r1["products"][0]["variants"][0]["variant_id"]
    r2 = await execute_tool(
        db_session, shopify=fake_shopify, razorpay=real_razorpay, config=_config, ctx=ctx,
        tool_name="create_cart", raw_arguments={"lines": [{"variant_id": variant_id, "quantity": 1}]},
    )
    r3 = await execute_tool(
        db_session, shopify=fake_shopify, razorpay=real_razorpay, config=_config, ctx=ctx,
        tool_name="create_checkout", raw_arguments={"cart_id": r2["cart_id"]},
    )
    checkout_id = r3["checkout_id"]
    r4 = await execute_tool(
        db_session, shopify=fake_shopify, razorpay=real_razorpay, config=_config, ctx=ctx,
        tool_name="complete_checkout", raw_arguments={"checkout_id": checkout_id},
    )
    razorpay_order_id = r4["razorpay_order_id"]

    payload = {
        "entity": "event",
        "event": "payment.captured",
        "payload": {
            "payment": {
                "entity": {
                    "id": "pay_realwebhooktest001",
                    "order_id": razorpay_order_id,
                    "status": "captured",
                    "amount": 49900,
                    "currency": "INR",
                    "method": "card",
                }
            }
        },
        "created_at": 1234567890,
    }
    body = json.dumps(payload).encode("utf-8")
    # Real HMAC-SHA256 signature using the real RAZORPAY_WEBHOOK_SECRET,
    # verified by the real razorpay.Client.utility.verify_webhook_signature.
    real_signature = compute_hmac_sha256_hex(_config.razorpay.webhook_secret, body)

    result = await handle_razorpay_webhook(
        db_session, real_razorpay, fake_shopify, body=body, signature=real_signature, request_id="real-webhook-test-1"
    )
    assert result["status"] == "processed"
    assert result["new_status"] == "CAPTURED"

    payment = await get_payment(db_session, r4["payment_id"])
    assert payment.status == PaymentStatus.CAPTURED
    assert payment.razorpay_payment_id == "pay_realwebhooktest001"

    from agent_commerce.commerce.orders import get_order_for_checkout

    order = await get_order_for_checkout(db_session, checkout_id=checkout_id)
    assert order is not None
    assert order.status == OrderStatus.PAID

    from agent_commerce.audit.ledger import list_for_transaction

    events = await list_for_transaction(db_session, resource_id=checkout_id)
    action_names = {e.action for e in events}
    assert "PAYMENT_CAPTURED" in action_names
    assert "PAYMENT_RECONCILED" in action_names
    assert "ORDER_CONFIRMED" in action_names

    # Duplicate delivery of the identical (still correctly signed) webhook
    # must be a no-op, not a double-apply (prompt.md s10/s28/s53).
    duplicate_result = await handle_razorpay_webhook(
        db_session, real_razorpay, fake_shopify, body=body, signature=real_signature, request_id="real-webhook-test-2"
    )
    assert duplicate_result["status"] == "duplicate_ignored"


@pytest.mark.asyncio
async def test_invalid_signature_rejected_by_real_verification(real_razorpay):
    """s48 implicit requirement (and s28): a forged/incorrect webhook signature
    must be rejected -- verified against the REAL verify_webhook_signature,
    not a stub."""
    body = b'{"entity": "event", "event": "payment.captured", "payload": {}}'
    with pytest.raises(WebhookVerificationError):
        await handle_razorpay_webhook(
            None, real_razorpay, None, body=body, signature="0" * 64, request_id="bad-sig-test"
        )


@pytest.mark.asyncio
async def test_missing_signature_rejected(real_razorpay):
    body = b'{"entity": "event", "event": "payment.captured", "payload": {}}'
    with pytest.raises(WebhookVerificationError):
        await handle_razorpay_webhook(
            None, real_razorpay, None, body=body, signature=None, request_id="missing-sig-test"
        )
