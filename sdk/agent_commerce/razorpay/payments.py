"""Payment row CRUD + state machine enforcement.

The ONLY place that mutates db.models.Payment.status. Every transition is
checked against core.types.PAYMENT_TRANSITIONS -- callers (razorpay/orders.py,
razorpay/reconciliation.py, mcp/tools.py) must go through transition_payment
rather than setting `.status` directly, so an invalid transition (e.g.
CAPTURED -> PENDING) raises instead of silently corrupting state
(prompt.md s27/s52).
"""
from __future__ import annotations

from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from agent_commerce.core.errors import InvalidStateTransitionError, NotFoundError
from agent_commerce.core.types import PAYMENT_TRANSITIONS, PaymentStatus
from agent_commerce.db.models import Payment


async def create_pending_payment(
    session: AsyncSession, *, checkout_id: str, razorpay_order_id: str, amount_minor_units: int, currency: str
) -> Payment:
    payment = Payment(
        checkout_id=checkout_id,
        razorpay_order_id=razorpay_order_id,
        status=PaymentStatus.PENDING,
        amount_minor_units=amount_minor_units,
        currency=currency,
    )
    session.add(payment)
    await session.flush()
    return payment


def _check_transition(payment: Payment, new_status: PaymentStatus) -> None:
    if new_status == payment.status:
        return  # idempotent no-op, e.g. a duplicate webhook re-delivering the same terminal state
    allowed = PAYMENT_TRANSITIONS.get(payment.status, set())
    if new_status not in allowed:
        raise InvalidStateTransitionError(
            f"cannot transition payment {payment.id} from {payment.status.value} to {new_status.value}",
            payment_id=payment.id,
            from_status=payment.status.value,
            to_status=new_status.value,
        )


async def transition_payment(
    session: AsyncSession,
    payment: Payment,
    new_status: PaymentStatus,
    *,
    razorpay_payment_id: str | None = None,
    failure_reason: str | None = None,
    raw_webhook_payload: dict | None = None,
) -> Payment:
    _check_transition(payment, new_status)
    payment.status = new_status
    if razorpay_payment_id is not None:
        payment.razorpay_payment_id = razorpay_payment_id
    if failure_reason is not None:
        payment.failure_reason = failure_reason
    if raw_webhook_payload is not None:
        payment.raw_webhook_payload = raw_webhook_payload
    await session.flush()
    return payment


async def get_payment(session: AsyncSession, payment_id: str) -> Payment:
    payment = await session.get(Payment, payment_id)
    if payment is None:
        raise NotFoundError(f"payment {payment_id} not found", payment_id=payment_id)
    return payment


async def get_latest_payment_for_checkout(session: AsyncSession, *, checkout_id: str) -> Payment | None:
    return await session.scalar(
        select(Payment).where(Payment.checkout_id == checkout_id).order_by(Payment.created_at.desc())
    )


async def get_payment_by_razorpay_order_id(session: AsyncSession, razorpay_order_id: str) -> Payment | None:
    return await session.scalar(
        select(Payment)
        .where(Payment.razorpay_order_id == razorpay_order_id)
        .order_by(Payment.created_at.desc())
    )


async def count_payments_for_checkout(session: AsyncSession, *, checkout_id: str) -> int:
    """Used by mcp/tools.py to build complete_checkout's idempotency key as
    f"{checkout_id}:{attempt_number}". A retry after a prior payment FAILED
    must get a NEW attempt number (so it creates a fresh Razorpay order)
    while a true duplicate/race of the SAME in-flight attempt must get the
    SAME attempt number (so it replays instead of double-charging). Counting
    existing Payment rows achieves both: the count only increases once a
    prior attempt's Payment row actually exists (i.e. after that attempt's
    create_order call committed), so two requests racing before either
    commits still see the same count and correctly dedupe."""
    count = await session.scalar(select(func.count()).select_from(Payment).where(Payment.checkout_id == checkout_id))
    return count or 0
