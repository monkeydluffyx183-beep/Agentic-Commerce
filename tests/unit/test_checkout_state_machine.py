"""State-machine coverage for prompt.md s52: every documented legal Checkout/
Payment/Order transition must succeed, and at least one illegal transition per
state machine must raise InvalidStateTransitionError.

commerce/checkout.py's `_transition` is private, but it is exercised via the
public `transition_checkout` (a thin re-export used by razorpay/reconciliation.py)
and `decide_approval`. Payment/Order transitions go through their own public
`transition_payment` / commerce.orders._transition (imported directly -- no
public re-export exists for Order, so we import the module-private helper the
same way commerce/orders.py's own callers do internally).
"""
from __future__ import annotations

import pytest
from agent_commerce.commerce.checkout import transition_checkout
from agent_commerce.commerce.orders import _transition as order_transition
from agent_commerce.core.errors import InvalidStateTransitionError
from agent_commerce.core.types import (
    CHECKOUT_TRANSITIONS,
    ORDER_TRANSITIONS,
    PAYMENT_TRANSITIONS,
    CheckoutStatus,
    OrderStatus,
    PaymentStatus,
)
from agent_commerce.db.models import Checkout, Order, Payment
from agent_commerce.razorpay.payments import transition_payment


def _bare_checkout(status: CheckoutStatus) -> Checkout:
    return Checkout(status=status)


def _bare_order(status: OrderStatus) -> Order:
    return Order(status=status)


def _bare_payment(status: PaymentStatus) -> Payment:
    return Payment(
        checkout_id="fake-checkout-id",
        razorpay_order_id="fake-razorpay-order-id",
        status=status,
        amount_minor_units=100,
        currency="INR",
    )


class TestCheckoutTransitions:
    @pytest.mark.parametrize(
        "from_status,to_status",
        [
            (from_status, to_status)
            for from_status, allowed in CHECKOUT_TRANSITIONS.items()
            for to_status in allowed
        ],
    )
    def test_every_documented_checkout_transition_succeeds(self, from_status, to_status):
        checkout = _bare_checkout(from_status)
        transition_checkout(checkout, to_status)
        assert checkout.status == to_status

    def test_paid_to_awaiting_approval_is_illegal(self):
        checkout = _bare_checkout(CheckoutStatus.PAID)
        with pytest.raises(InvalidStateTransitionError):
            transition_checkout(checkout, CheckoutStatus.AWAITING_APPROVAL)

    def test_paid_is_terminal(self):
        checkout = _bare_checkout(CheckoutStatus.PAID)
        for target in CheckoutStatus:
            if target == CheckoutStatus.PAID:
                continue
            with pytest.raises(InvalidStateTransitionError):
                transition_checkout(checkout, target)

    def test_created_to_paid_directly_is_illegal(self):
        checkout = _bare_checkout(CheckoutStatus.CREATED)
        with pytest.raises(InvalidStateTransitionError):
            transition_checkout(checkout, CheckoutStatus.PAID)


class TestPaymentTransitions:
    @pytest.mark.asyncio
    @pytest.mark.parametrize(
        "from_status,to_status",
        [
            (from_status, to_status)
            for from_status, allowed in PAYMENT_TRANSITIONS.items()
            for to_status in allowed
        ],
    )
    async def test_every_documented_payment_transition_succeeds(self, db_session, from_status, to_status):
        payment = _bare_payment(from_status)
        await transition_payment(db_session, payment, to_status)
        assert payment.status == to_status

    @pytest.mark.asyncio
    async def test_captured_to_pending_is_illegal(self, db_session):
        payment = _bare_payment(PaymentStatus.CAPTURED)
        with pytest.raises(InvalidStateTransitionError):
            await transition_payment(db_session, payment, PaymentStatus.PENDING)

    @pytest.mark.asyncio
    async def test_captured_is_terminal(self, db_session):
        for target in PaymentStatus:
            if target == PaymentStatus.CAPTURED:
                continue
            payment = _bare_payment(PaymentStatus.CAPTURED)
            with pytest.raises(InvalidStateTransitionError):
                await transition_payment(db_session, payment, target)


class TestOrderTransitions:
    @pytest.mark.parametrize(
        "from_status,to_status",
        [
            (from_status, to_status)
            for from_status, allowed in ORDER_TRANSITIONS.items()
            for to_status in allowed
        ],
    )
    def test_every_documented_order_transition_succeeds(self, from_status, to_status):
        order = _bare_order(from_status)
        order_transition(order, to_status)
        assert order.status == to_status

    def test_paid_to_payment_pending_is_illegal(self):
        order = _bare_order(OrderStatus.PAID)
        with pytest.raises(InvalidStateTransitionError):
            order_transition(order, OrderStatus.PAYMENT_PENDING)

    def test_created_to_paid_directly_is_illegal(self):
        order = _bare_order(OrderStatus.CREATED)
        with pytest.raises(InvalidStateTransitionError):
            order_transition(order, OrderStatus.PAID)

    def test_paid_is_terminal(self):
        for target in OrderStatus:
            if target == OrderStatus.PAID:
                continue
            order = _bare_order(OrderStatus.PAID)
            with pytest.raises(InvalidStateTransitionError):
                order_transition(order, target)
