"""Signature verification helpers layered on top of core.ports.RazorpayPort.

Kept separate from razorpay/client.py so commerce/webhook code depends on
these narrow, semantically-named functions rather than reaching into the
port's raw verify_* methods directly -- mirrors the prompt.md s28 pipeline
(verify signature -> deduplicate -> process -> reconcile).
"""
from __future__ import annotations

from agent_commerce.core.errors import WebhookVerificationError
from agent_commerce.core.ports import RazorpayPort


def verify_razorpay_webhook(razorpay: RazorpayPort, *, body: bytes, signature: str | None) -> None:
    """Raises WebhookVerificationError if the signature is missing or invalid.
    Never process a webhook payload before this passes (prompt.md s10/s28)."""
    if not signature or not razorpay.verify_webhook_signature(body=body, signature=signature):
        raise WebhookVerificationError("invalid or missing Razorpay webhook signature")


def verify_razorpay_payment_signature(
    razorpay: RazorpayPort, *, order_id: str, payment_id: str, signature: str | None
) -> None:
    """For the client-side checkout success callback path (razorpay_order_id +
    razorpay_payment_id + razorpay_signature) -- NOT used by our server-driven
    flow (we create the order server-side and rely on the webhook instead), but
    provided so a future browser Checkout.js integration has a verified path
    that doesn't trust the callback alone."""
    if not signature or not razorpay.verify_payment_signature(
        order_id=order_id, payment_id=payment_id, signature=signature
    ):
        raise WebhookVerificationError("invalid Razorpay payment signature")
