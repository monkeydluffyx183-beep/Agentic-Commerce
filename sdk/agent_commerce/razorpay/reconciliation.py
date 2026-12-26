"""Reconciliation: applies a Razorpay payment entity's state to our local
Payment/Checkout/Order rows. Shared by two entry points (prompt.md s28's
"reconcile current state" step, and s53's "do not assume webhooks are
delivered exactly once"):

  - razorpay/webhooks.py -- push path, triggered by a verified webhook event.
  - reconcile_from_live_fetch (this module) -- pull path, for a payment stuck
    in PENDING/UNKNOWN because its webhook was never delivered. Call this from
    a `get_payment_status` tool call or a periodic job: it calls
    RazorpayPort.fetch_payment directly and applies the exact same transition
    logic, so the two paths can never diverge in what they consider a valid
    state change.

Both paths funnel through `apply_payment_state`, making this the single place
that mutates Payment -> Checkout -> Order together.
"""
from __future__ import annotations

from sqlalchemy.ext.asyncio import AsyncSession

from agent_commerce.audit import events as audit_events
from agent_commerce.audit.ledger import record as audit_record
from agent_commerce.core.ports import RazorpayPaymentDTO, RazorpayPort, ShopifyPort
from agent_commerce.core.types import CheckoutStatus, PaymentStatus
from agent_commerce.db.models import Checkout, Payment
from agent_commerce.razorpay.payments import transition_payment


def _map_razorpay_status(raw_status: str) -> PaymentStatus:
    return {
        "created": PaymentStatus.CREATED,
        "authorized": PaymentStatus.PENDING,
        "captured": PaymentStatus.CAPTURED,
        "failed": PaymentStatus.FAILED,
        "refunded": PaymentStatus.CAPTURED,  # refund is a distinct Razorpay concern (prompt.md s12); the capture itself already happened
    }.get(raw_status, PaymentStatus.UNKNOWN)


async def apply_payment_state(
    session: AsyncSession, *, shopify: ShopifyPort, payment: Payment, dto: RazorpayPaymentDTO, request_id: str, source: str
) -> dict:
    """source: "webhook" | "reconciliation" -- flows into the AuditEvent so the
    dashboard can distinguish a push-driven vs pull-driven state change.
    `shopify` is threaded through to _apply_captured's Draft Order completion
    -- passed explicitly (never built from the global factory here) so this
    module stays testable with an injected fake, matching every other
    call site in the codebase (mcp/tools.py, commerce/*)."""
    new_status = _map_razorpay_status(dto.status)
    if new_status == payment.status:
        return {"status": "already_reconciled", "payment_id": payment.id}

    await transition_payment(
        session, payment, new_status, razorpay_payment_id=dto.id, failure_reason=dto.error_description
    )

    checkout = await session.get(Checkout, payment.checkout_id)
    if new_status == PaymentStatus.CAPTURED:
        await _apply_captured(session, shopify, checkout=checkout, payment=payment, dto=dto, request_id=request_id, source=source)
    elif new_status == PaymentStatus.FAILED:
        await _apply_failed(session, checkout=checkout, payment=payment, dto=dto, request_id=request_id, source=source)

    return {"status": "processed", "payment_id": payment.id, "new_status": new_status.value}


async def _apply_captured(session: AsyncSession, shopify: ShopifyPort, *, checkout: Checkout, payment: Payment, dto: RazorpayPaymentDTO, request_id: str, source: str) -> None:
    from agent_commerce.commerce.checkout import transition_checkout
    from agent_commerce.commerce.orders import get_order_for_checkout, mark_paid

    transition_checkout(checkout, CheckoutStatus.PAID)
    order = await get_order_for_checkout(session, checkout_id=checkout.id)
    if order is not None:
        await mark_paid(session, shopify, order=order, checkout=checkout)

    # resource_id anchors to the checkout (not payment.id) for every event in
    # this checkout's lifecycle, matching CHECKOUT_CREATED/RAZORPAY_ORDER_CREATED
    # /PAYMENT_PENDING -- so audit.ledger.list_for_transaction(resource_id=
    # checkout_id) (used by the MCP transaction:// resource and the dashboard's
    # transaction detail timeline, prompt.md s44) sees the full sequence.
    await audit_record(
        session, request_id=request_id, source=source, action=audit_events.PAYMENT_CAPTURED,
        resource_type="checkout", resource_id=checkout.id, razorpay_payment_id=dto.id, result="success",
        metadata={"payment_id": payment.id},
    )
    await audit_record(
        session, request_id=request_id, source=source, action=audit_events.PAYMENT_RECONCILED,
        resource_type="checkout", resource_id=checkout.id, razorpay_payment_id=dto.id, result="success",
    )
    await audit_record(
        session, request_id=request_id, source=source, action=audit_events.ORDER_CONFIRMED,
        resource_type="checkout", resource_id=checkout.id, result="success",
    )


async def _apply_failed(session: AsyncSession, *, checkout: Checkout, payment: Payment, dto: RazorpayPaymentDTO, request_id: str, source: str) -> None:
    from agent_commerce.commerce.checkout import transition_checkout
    from agent_commerce.commerce.orders import get_order_for_checkout, mark_payment_failed

    transition_checkout(checkout, CheckoutStatus.PAYMENT_FAILED)
    order = await get_order_for_checkout(session, checkout_id=checkout.id)
    if order is not None:
        await mark_payment_failed(session, order=order)

    await audit_record(
        session, request_id=request_id, source=source, action=audit_events.PAYMENT_FAILED,
        resource_type="checkout", resource_id=checkout.id, razorpay_payment_id=dto.id, result="failure",
        failure_reason=dto.error_description, metadata={"payment_id": payment.id},
    )
    await audit_record(
        session, request_id=request_id, source=source, action=audit_events.ORDER_PAYMENT_FAILED,
        resource_type="checkout", resource_id=checkout.id, result="failure", failure_reason=dto.error_description,
    )


async def reconcile_from_live_fetch(
    session: AsyncSession, razorpay: RazorpayPort, shopify: ShopifyPort, *, payment: Payment, request_id: str
) -> dict:
    """Pull-path reconciliation (prompt.md s28), for a payment whose webhook may
    never have been delivered. If a razorpay_payment_id is already known (a
    prior webhook/callback told us which Razorpay payment object corresponds
    to this order), fetch it directly. Otherwise call
    RazorpayPort.fetch_payments_for_order -- Razorpay's own mechanism for
    "what payment(s) exist against this order" -- and reconcile from the most
    recent one; this is what actually resolves an order that captured
    entirely without any webhook reaching us."""
    if payment.razorpay_payment_id:
        dto = await razorpay.fetch_payment(payment.razorpay_payment_id)
        return await apply_payment_state(session, shopify=shopify, payment=payment, dto=dto, request_id=request_id, source="reconciliation")

    payments = await razorpay.fetch_payments_for_order(payment.razorpay_order_id)
    if not payments:
        return {"status": "no_change", "reason": "no payments recorded against this order yet"}

    # Razorpay allows multiple payment attempts per order (e.g. a failed
    # attempt followed by a successful retry within the same order); prefer a
    # captured one if any exists, else the most recently attempted.
    captured = next((p for p in payments if p.status == "captured"), None)
    dto = captured or payments[-1]
    return await apply_payment_state(session, shopify=shopify, payment=payment, dto=dto, request_id=request_id, source="reconciliation")
