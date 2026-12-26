"""Thin async adapter over the official `razorpay` Python SDK, satisfying
core.ports.RazorpayPort. This is the ONLY place that constructs a
razorpay.Client or calls its methods directly -- razorpay/orders.py,
payments.py, webhooks.py, reconciliation.py all go through this.

The razorpay SDK is synchronous (built on `requests`); every call here runs
on a worker thread via asyncio.to_thread so it never blocks the event loop.

Uses Razorpay TEST MODE credentials only (RAZORPAY_KEY_ID/RAZORPAY_KEY_SECRET
from config.py, already verified to start with 'rzp_test'). payment_capture=1
is passed on order creation, matching Razorpay's standard Checkout.js flow
(auto-capture on successful authorization) -- our own Payment.status is still
never set to CAPTURED except from a verified webhook/fetch response
(prompt.md s27), so auto-capture here does not weaken that guarantee.
"""
from __future__ import annotations

import asyncio

import razorpay
from razorpay.errors import BadRequestError, GatewayError, ServerError, SignatureVerificationError

from agent_commerce.config import RazorpayConfig
from agent_commerce.core.errors import RazorpayAPIError
from agent_commerce.core.ports import RazorpayOrderDTO, RazorpayPaymentDTO


def _to_order_dto(raw: dict) -> RazorpayOrderDTO:
    return RazorpayOrderDTO(
        id=raw["id"],
        amount_minor_units=int(raw["amount"]),
        currency=raw["currency"],
        status=raw["status"],
        receipt=raw.get("receipt"),
    )


def _to_payment_dto(raw: dict) -> RazorpayPaymentDTO:
    return RazorpayPaymentDTO(
        id=raw["id"],
        order_id=raw.get("order_id", ""),
        status=raw["status"],
        amount_minor_units=int(raw["amount"]),
        currency=raw["currency"],
        method=raw.get("method"),
        error_code=raw.get("error_code"),
        error_description=raw.get("error_description"),
    )


class RazorpayClient:
    """Implements RazorpayPort against the real Razorpay TEST MODE API."""

    def __init__(self, config: RazorpayConfig) -> None:
        if not config.is_configured:
            raise ValueError("RazorpayClient requires RAZORPAY_KEY_ID and RAZORPAY_KEY_SECRET")
        self._config = config
        self._client = razorpay.Client(auth=(config.key_id, config.key_secret))

    async def create_order(
        self, *, amount_minor_units: int, currency: str, receipt: str, notes: dict[str, str]
    ) -> RazorpayOrderDTO:
        def _call() -> dict:
            try:
                return self._client.order.create(
                    data={
                        "amount": amount_minor_units,
                        "currency": currency,
                        "receipt": receipt,
                        "notes": notes,
                        "payment_capture": 1,
                    }
                )
            except (BadRequestError, GatewayError, ServerError) as exc:
                raise RazorpayAPIError(str(exc)) from exc

        raw = await asyncio.to_thread(_call)
        return _to_order_dto(raw)

    async def fetch_order(self, order_id: str) -> RazorpayOrderDTO:
        def _call() -> dict:
            try:
                return self._client.order.fetch(order_id)
            except (BadRequestError, GatewayError, ServerError) as exc:
                raise RazorpayAPIError(str(exc)) from exc

        raw = await asyncio.to_thread(_call)
        return _to_order_dto(raw)

    async def fetch_payment(self, payment_id: str) -> RazorpayPaymentDTO:
        def _call() -> dict:
            try:
                return self._client.payment.fetch(payment_id)
            except (BadRequestError, GatewayError, ServerError) as exc:
                raise RazorpayAPIError(str(exc)) from exc

        raw = await asyncio.to_thread(_call)
        return _to_payment_dto(raw)

    async def fetch_payments_for_order(self, order_id: str) -> list[RazorpayPaymentDTO]:
        def _call() -> dict:
            try:
                return self._client.order.payments(order_id)
            except (BadRequestError, GatewayError, ServerError) as exc:
                raise RazorpayAPIError(str(exc)) from exc

        raw = await asyncio.to_thread(_call)
        return [_to_payment_dto(item) for item in raw.get("items", [])]

    def verify_payment_signature(self, *, order_id: str, payment_id: str, signature: str) -> bool:
        try:
            return self._client.utility.verify_payment_signature(
                {
                    "razorpay_order_id": order_id,
                    "razorpay_payment_id": payment_id,
                    "razorpay_signature": signature,
                }
            )
        except SignatureVerificationError:
            return False

    def verify_webhook_signature(self, *, body: bytes, signature: str) -> bool:
        if not self._config.webhook_secret:
            return False
        try:
            return self._client.utility.verify_webhook_signature(
                body.decode("utf-8"), signature, self._config.webhook_secret
            )
        except SignatureVerificationError:
            return False
