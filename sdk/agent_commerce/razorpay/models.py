"""Pydantic models for raw Razorpay webhook payloads. Kept loose (`extra`
fields ignored by default in pydantic) since Razorpay's webhook payload has
many optional/event-specific fields we don't need -- we only pull id/order_id/
status/amount/currency/error_code/error_description, all handled by
core.ports.RazorpayPaymentDTO. These models exist to give
razorpay/webhooks.py typed access to the *event envelope* (event name, which
entity it contains) without hand-parsing dicts.
"""
from __future__ import annotations

from pydantic import BaseModel


class RazorpayWebhookPaymentEntity(BaseModel):
    id: str
    order_id: str | None = None
    status: str
    amount: int
    currency: str
    method: str | None = None
    error_code: str | None = None
    error_description: str | None = None


class RazorpayWebhookPayload(BaseModel):
    """Only the `payment` entity is modeled -- our tool surface never needs
    refund/order/settlement webhook payloads (prompt.md s12/s38: those stay on
    Razorpay's own MCP/API surface)."""

    payment: dict | None = None

    @property
    def payment_entity(self) -> RazorpayWebhookPaymentEntity | None:
        if self.payment is None:
            return None
        entity = self.payment.get("entity")
        if entity is None:
            return None
        return RazorpayWebhookPaymentEntity.model_validate(entity)


class RazorpayWebhookEvent(BaseModel):
    entity: str
    event: str
    payload: RazorpayWebhookPayload
    created_at: int | None = None
