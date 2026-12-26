"""Provider webhook endpoints (prompt.md s10/s28).

No cookie/bearer auth: authenticity comes from the provider's HMAC signature
over the RAW request body, which is why both handlers read `await request.body()`
rather than a parsed Pydantic model -- re-serializing JSON would change the bytes
and break signature verification.

Both paths are verify -> dedupe -> process -> reconcile -> audit. A bad or
missing signature raises WebhookVerificationError, which the app's exception
handler maps to a 4xx without any processing having occurred.
"""
from __future__ import annotations

import hashlib

from agent_commerce.audit import events as audit_events
from agent_commerce.audit.ledger import record as audit_record
from agent_commerce.core.errors import WebhookVerificationError
from agent_commerce.core.ports import RazorpayPort, ShopifyPort
from agent_commerce.db.models import WebhookEvent
from agent_commerce.razorpay.webhooks import handle_razorpay_webhook
from fastapi import APIRouter, Depends, Header, Request
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from api.app.deps import get_db, get_razorpay_port, get_shopify_port, new_request_id

router = APIRouter()


@router.post("/razorpay")
async def razorpay_webhook(
    request: Request,
    x_razorpay_signature: str | None = Header(default=None, alias="X-Razorpay-Signature"),
    db: AsyncSession = Depends(get_db),
    razorpay: RazorpayPort = Depends(get_razorpay_port),
    shopify: ShopifyPort = Depends(get_shopify_port),
):
    body = await request.body()
    return await handle_razorpay_webhook(
        db,
        razorpay,
        shopify,
        body=body,
        signature=x_razorpay_signature,
        request_id=new_request_id(),
    )


@router.post("/shopify")
async def shopify_webhook(
    request: Request,
    x_shopify_hmac_sha256: str | None = Header(default=None, alias="X-Shopify-Hmac-Sha256"),
    x_shopify_topic: str | None = Header(default=None, alias="X-Shopify-Topic"),
    x_shopify_webhook_id: str | None = Header(default=None, alias="X-Shopify-Webhook-Id"),
    db: AsyncSession = Depends(get_db),
    shopify: ShopifyPort = Depends(get_shopify_port),
):
    """Shopify webhook receipt: signature-verified and deduplicated, then
    recorded. Catalog changes are NOT applied from the payload -- commerce/
    catalog.py re-reads live from the Admin API on the next search/get (Shopify
    stays authoritative, prompt.md s9/s51), so a webhook here is a change
    *notification*, not a source of truth to merge.

    Dedupe key: Shopify's own `X-Shopify-Webhook-Id` header (a unique composite
    key per delivery, per Shopify's delivery-structure docs) when present,
    falling back to a hash of the raw body.
    """
    body = await request.body()

    if not x_shopify_hmac_sha256 or not shopify.verify_webhook(body, x_shopify_hmac_sha256):
        raise WebhookVerificationError("invalid or missing Shopify webhook signature")

    body_hash = hashlib.sha256(body).hexdigest()
    event_id = x_shopify_webhook_id or body_hash

    existing = await db.scalar(
        select(WebhookEvent).where(WebhookEvent.source == "shopify", WebhookEvent.event_id == event_id)
    )
    if existing is not None:
        return {"status": "duplicate_ignored"}

    db.add(
        WebhookEvent(
            source="shopify",
            event_id=event_id,
            event_type=x_shopify_topic or "unknown",
            payload_hash=body_hash,
        )
    )
    await db.flush()

    await audit_record(
        db,
        request_id=new_request_id(),
        source="webhook",
        action=audit_events.SHOPIFY_WEBHOOK_RECEIVED,
        result="success",
        metadata={"topic": x_shopify_topic},
    )
    return {"status": "processed", "topic": x_shopify_topic}
