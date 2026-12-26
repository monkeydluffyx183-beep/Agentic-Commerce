"""Razorpay webhook handling: verify -> deduplicate -> process -> reconcile
-> audit (prompt.md s28).

Event identity for dedup: Razorpay's classic webhook payload
(`{"entity": "event", "event": "payment.captured", "payload": {"payment":
{"entity": {...}}}, ...}`) does not carry a guaranteed distinct event-id field
in every account/dashboard configuration the way e.g. Stripe does. Rather than
assume an unverified header name, we dedupe on a SHA-256 hash of the exact raw
body bytes (`security.idempotency.hash_payload`-style) stored as
`WebhookEvent.event_id`. Razorpay retries a webhook by resending the identical
payload, so this is a safe and correct dedup key without depending on an
unconfirmed field. Revisit if real webhook testing (once
RAZORPAY_WEBHOOK_SECRET is provided) shows a distinct id is always present.
"""
from __future__ import annotations

import hashlib
import json
from datetime import UTC, datetime

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from agent_commerce.audit import events as audit_events
from agent_commerce.audit.ledger import record as audit_record
from agent_commerce.core.ports import RazorpayPaymentDTO, RazorpayPort, ShopifyPort
from agent_commerce.db.models import WebhookEvent
from agent_commerce.razorpay.models import RazorpayWebhookEvent, RazorpayWebhookPaymentEntity
from agent_commerce.razorpay.payments import get_payment_by_razorpay_order_id
from agent_commerce.razorpay.reconciliation import apply_payment_state
from agent_commerce.razorpay.verification import verify_razorpay_webhook


def _body_hash(body: bytes) -> str:
    return hashlib.sha256(body).hexdigest()


async def handle_razorpay_webhook(
    session: AsyncSession, razorpay: RazorpayPort, shopify: ShopifyPort, *, body: bytes, signature: str | None, request_id: str
) -> dict:
    """Returns {"status": "processed"} or {"status": "duplicate_ignored"} or
    {"status": "ignored", "reason": ...} for an event we don't act on.
    Raises WebhookVerificationError for a bad/missing signature -- caller
    (api/app/routes) should map that to HTTP 400."""
    verify_razorpay_webhook(razorpay, body=body, signature=signature)

    event_hash = _body_hash(body)
    existing = await session.scalar(
        select(WebhookEvent).where(WebhookEvent.source == "razorpay", WebhookEvent.event_id == event_hash)
    )
    if existing is not None:
        return {"status": "duplicate_ignored"}

    raw = json.loads(body)
    event = RazorpayWebhookEvent.model_validate(raw)

    webhook_row = WebhookEvent(
        source="razorpay", event_id=event_hash, event_type=event.event, payload_hash=event_hash
    )
    session.add(webhook_row)
    await session.flush()

    await audit_record(
        session,
        request_id=request_id,
        source="webhook",
        action=audit_events.RAZORPAY_WEBHOOK_RECEIVED,
        result="success",
        metadata={"event_type": event.event},
    )

    payment_entity = event.payload.payment_entity
    if payment_entity is None:
        webhook_row.processed_at = datetime.now(UTC)
        await session.flush()
        return {"status": "ignored", "reason": "no payment entity in payload"}

    result = await _reconcile_payment_event(session, shopify, event_type=event.event, payment_entity=payment_entity, request_id=request_id)
    webhook_row.processed_at = datetime.now(UTC)
    await session.flush()
    return result


# Razorpay's webhook event names use dotted "payment.captured"/"payment.failed"
# status labels distinct from the fetch-API's plain "captured"/"failed" --
# normalize to the same vocabulary reconciliation.py's DTO mapper expects.
_EVENT_TO_FETCH_STATUS = {
    "payment.captured": "captured",
    "payment.failed": "failed",
    "payment.authorized": "authorized",
}


async def _reconcile_payment_event(
    session: AsyncSession, shopify: ShopifyPort, *, event_type: str, payment_entity: RazorpayWebhookPaymentEntity, request_id: str
) -> dict:
    if payment_entity.order_id is None:
        return {"status": "ignored", "reason": "payment entity has no order_id"}

    fetch_status = _EVENT_TO_FETCH_STATUS.get(event_type)
    if fetch_status is None:
        return {"status": "ignored", "reason": f"unhandled event type {event_type}"}

    payment = await get_payment_by_razorpay_order_id(session, payment_entity.order_id)
    if payment is None:
        return {"status": "ignored", "reason": f"no local payment for razorpay order {payment_entity.order_id}"}

    dto = RazorpayPaymentDTO(
        id=payment_entity.id,
        order_id=payment_entity.order_id,
        status=fetch_status,
        amount_minor_units=payment_entity.amount,
        currency=payment_entity.currency,
        method=payment_entity.method,
        error_code=payment_entity.error_code,
        error_description=payment_entity.error_description,
    )
    return await apply_payment_state(session, shopify=shopify, payment=payment, dto=dto, request_id=request_id, source="webhook")
