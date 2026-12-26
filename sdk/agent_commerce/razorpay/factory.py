"""Single decision point for which RazorpayPort implementation is active.

Unlike shopify/factory.py, there is no "demo" Razorpay client: Razorpay owns
real money movement, and prompt.md s27/s58 forbid ever marking a payment
CAPTURED without a genuine Razorpay response/webhook. When credentials are
absent, every method raises ConfigurationError -- deferred to call time, not
to injection time, so the entire read/browse/cart/checkout/policy/approval
flow (the first vertical slice, prompt.md s67) works with no Razorpay
credentials at all. Only the MONEY-classified tools (create_checkout's
policy step needs no Razorpay call; complete_checkout does) fail, with a
clear "Razorpay Test Mode integration is ready to wire" message rather than a
silent fake success.

Tests use tests/fakes.FakeRazorpayClient directly instead of this factory.
"""
from __future__ import annotations

from agent_commerce.config import RazorpayConfig
from agent_commerce.core.errors import ConfigurationError
from agent_commerce.core.ports import RazorpayOrderDTO, RazorpayPaymentDTO, RazorpayPort

_NOT_CONFIGURED_MESSAGE = (
    "Razorpay Test Mode integration is ready to wire. I need the TEST MODE: "
    "RAZORPAY_KEY_ID, RAZORPAY_KEY_SECRET, RAZORPAY_WEBHOOK_SECRET. "
    "Please provide test credentials only. Store them in environment variables; "
    "do not put them in source code."
)


class NullRazorpayClient:
    """Satisfies RazorpayPort so the app boots and every read-path route/tool
    works with Razorpay unconfigured; any actual payment operation raises."""

    async def create_order(self, *, amount_minor_units: int, currency: str, receipt: str, notes: dict[str, str]) -> RazorpayOrderDTO:
        raise ConfigurationError(_NOT_CONFIGURED_MESSAGE)

    async def fetch_order(self, order_id: str) -> RazorpayOrderDTO:
        raise ConfigurationError(_NOT_CONFIGURED_MESSAGE)

    async def fetch_payment(self, payment_id: str) -> RazorpayPaymentDTO:
        raise ConfigurationError(_NOT_CONFIGURED_MESSAGE)

    async def fetch_payments_for_order(self, order_id: str) -> list[RazorpayPaymentDTO]:
        raise ConfigurationError(_NOT_CONFIGURED_MESSAGE)

    def verify_payment_signature(self, *, order_id: str, payment_id: str, signature: str) -> bool:
        raise ConfigurationError(_NOT_CONFIGURED_MESSAGE)

    def verify_webhook_signature(self, *, body: bytes, signature: str) -> bool:
        raise ConfigurationError(_NOT_CONFIGURED_MESSAGE)


_null_singleton = NullRazorpayClient()


def build_razorpay_client(config: RazorpayConfig) -> RazorpayPort:
    if config.is_configured:
        from agent_commerce.razorpay.client import RazorpayClient

        return RazorpayClient(config)
    return _null_singleton
