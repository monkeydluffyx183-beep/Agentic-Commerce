"""Order reads + the payment-outcome transition. Shopify remains the order
system of record (prompt.md s25/s51) -- our `Order` row is a control-plane
pointer created once payment succeeds/fails, carrying just enough state for
audit/dashboard without inventing a parallel order model.
"""
from __future__ import annotations

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from agent_commerce.core.errors import InvalidStateTransitionError, NotFoundError
from agent_commerce.core.ports import ShopifyPort
from agent_commerce.core.types import ORDER_TRANSITIONS, OrderStatus, RequestContext, Scope
from agent_commerce.db.models import Checkout, Order
from agent_commerce.identity.grants import require_ownership, require_scope


def _transition(order: Order, new_status: OrderStatus) -> None:
    allowed = ORDER_TRANSITIONS.get(order.status, set())
    if new_status not in allowed:
        raise InvalidStateTransitionError(
            f"cannot transition order {order.id} from {order.status.value} to {new_status.value}",
            order_id=order.id,
        )
    order.status = new_status


async def create_pending_order(session: AsyncSession, *, checkout: Checkout) -> Order:
    """Created when payment is first attempted (PAYMENT_PENDING), not before --
    we never create fulfillment-visible order records for unpaid checkouts."""
    order = Order(
        merchant_id=checkout.merchant_id,
        user_id=checkout.user_id,
        checkout_id=checkout.id,
        status=OrderStatus.PAYMENT_PENDING,
        total_amount=checkout.total_amount,
        currency=checkout.currency,
    )
    session.add(order)
    await session.flush()
    return order


async def get_order_for_checkout(session: AsyncSession, *, checkout_id: str) -> Order | None:
    return await session.scalar(select(Order).where(Order.checkout_id == checkout_id))


async def mark_paid(session: AsyncSession, shopify: ShopifyPort, *, order: Order, checkout: Checkout) -> Order:
    """Completes the Shopify draft order (converting it to a real Shopify order)
    only after Razorpay payment is confirmed CAPTURED -- never before.

    ORDER_TRANSITIONS has no direct PAYMENT_FAILED -> PAID edge (a payment
    retry must pass back through PAYMENT_PENDING, matching how the Payment
    row itself transitions -- see razorpay/payments.py's
    PAYMENT_TRANSITIONS). If this order is being paid after a prior failed
    attempt, reset it to PAYMENT_PENDING first so the PAID transition is
    legal -- this is a same-request state repair, not a new audit-worthy
    event on its own (the caller already recorded PAYMENT_CAPTURED)."""
    if order.status == OrderStatus.PAYMENT_FAILED:
        _transition(order, OrderStatus.PAYMENT_PENDING)
    if checkout.shopify_draft_order_id:
        shopify_order = await shopify.complete_draft_order(checkout.shopify_draft_order_id)
        order.shopify_order_id = shopify_order.id
    _transition(order, OrderStatus.PAID)
    await session.flush()
    return order


async def mark_payment_failed(session: AsyncSession, *, order: Order) -> Order:
    if order.status == OrderStatus.PAYMENT_FAILED:
        return order  # already failed -- a retried webhook/reconciliation for the same failure, not a new transition
    _transition(order, OrderStatus.PAYMENT_FAILED)
    await session.flush()
    return order


async def get_order(session: AsyncSession, ctx: RequestContext, *, order_id: str) -> Order:
    require_scope(ctx, Scope.ORDERS_READ)
    order = await session.get(Order, order_id)
    if order is None:
        raise NotFoundError(f"order {order_id} not found", order_id=order_id)
    require_ownership(ctx.user_id, resource_user_id=order.user_id, resource_type="order", resource_id=order_id)
    return order


async def get_order_history(session: AsyncSession, ctx: RequestContext, *, limit: int = 50) -> list[Order]:
    require_scope(ctx, Scope.ORDERS_READ)
    rows = await session.scalars(
        select(Order).where(Order.user_id == ctx.user_id).order_by(Order.created_at.desc()).limit(limit)
    )
    return list(rows)
