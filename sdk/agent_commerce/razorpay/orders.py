"""Razorpay order creation, tied to a Checkout. Persists a RazorpayOrderRecord
alongside the real Razorpay order response so we have a local pointer without
duplicating Razorpay as a source of truth for order/payment state.
"""
from __future__ import annotations

from sqlalchemy.ext.asyncio import AsyncSession

from agent_commerce.core.ports import RazorpayOrderDTO, RazorpayPort
from agent_commerce.db.models import RazorpayOrderRecord


async def create_razorpay_order_for_checkout(
    session: AsyncSession,
    razorpay: RazorpayPort,
    *,
    checkout_id: str,
    amount_minor_units: int,
    currency: str,
    notes: dict[str, str],
) -> RazorpayOrderDTO:
    order = await razorpay.create_order(
        amount_minor_units=amount_minor_units, currency=currency, receipt=checkout_id, notes=notes
    )
    session.add(
        RazorpayOrderRecord(
            checkout_id=checkout_id,
            razorpay_order_id=order.id,
            amount_minor_units=order.amount_minor_units,
            currency=order.currency,
            status=order.status,
            raw_json={},
        )
    )
    await session.flush()
    return order
