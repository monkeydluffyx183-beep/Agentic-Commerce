"""Tool execution dispatcher -- the single choke point where a tool name + raw
arguments (ultimately originating from an LLM's function call, i.e. untrusted)
becomes a validated, scope-checked, policy-gated, audited action.

mcp/server.py (MCP transport) and agent/runtime.py (Ollama tool-calling loop)
both call `execute_tool` and nothing else -- neither reimplements business
logic, satisfying prompt.md s61 ("business logic must exist in one place").

Flow per call:
  1. security.validation.validate_tool_input -- rejects unknown tools and
     anything not matching the tool's strict Pydantic schema (prompt.md s33).
  2. identity.scopes.get_tool_metadata -- centralized scope/risk lookup; a
     missing scope is denied here before any commerce/* function runs.
  3. dispatch to the matching handler, which calls commerce/* (which itself
     re-checks scope + ownership -- defense in depth) and writes its own
     fine-grained audit events (CART_CREATED, CHECKOUT_CREATED,
     POLICY_EVALUATED, APPROVAL_REQUESTED, RAZORPAY_ORDER_CREATED, ...).
  4. any AgentCommerceError raised anywhere in the call is caught once here
     and turned into exactly one audit failure/denial event, then re-raised.

Handlers return plain JSON-serializable dicts -- never ORM objects -- since
this is the boundary that both MCP tool responses and REST API responses
consume directly.
"""
from __future__ import annotations

from collections.abc import Awaitable, Callable
from datetime import UTC, datetime
from typing import Any

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from agent_commerce.audit import events as audit_events
from agent_commerce.audit.decisions import build_decision_record
from agent_commerce.audit.ledger import record as audit_record
from agent_commerce.commerce import cart as cart_svc
from agent_commerce.commerce import catalog as catalog_svc
from agent_commerce.commerce import checkout as checkout_svc
from agent_commerce.commerce import growth as growth_svc
from agent_commerce.commerce import inventory as inventory_svc
from agent_commerce.commerce import orders as orders_svc
from agent_commerce.config import AppConfig
from agent_commerce.core.errors import (
    AgentCommerceError,
    ApprovalRequiredError,
    AuthorizationError,
    NotFoundError,
    OwnershipError,
)
from agent_commerce.core.ports import RazorpayPort, ShopifyPort
from agent_commerce.core.types import (
    CampaignType,
    CheckoutStatus,
    Currency,
    Money,
    PaymentStatus,
    PolicyDecision,
    RequestContext,
    money_str,
)
from agent_commerce.db.models import Cart, Checkout, Order, Payment
from agent_commerce.identity.scopes import get_tool_metadata
from agent_commerce.razorpay import orders as razorpay_orders_svc
from agent_commerce.razorpay import payments as razorpay_payments_svc
from agent_commerce.razorpay.reconciliation import reconcile_from_live_fetch
from agent_commerce.security.idempotency import hash_payload, idempotent
from agent_commerce.security.validation import StrictModel, validate_tool_input
from agent_commerce.support import service as support_svc

Handler = Callable[[AsyncSession, ShopifyPort, RazorpayPort, AppConfig, RequestContext, StrictModel], Awaitable[dict[str, Any]]]


def _fallback_action(tool_name: str) -> str:
    return f"TOOL_{tool_name.upper()}"


# ---------------------------------------------------------------------------
# Serialization helpers (ORM -> plain dict)
# ---------------------------------------------------------------------------


def _serialize_cart(cart: Cart) -> dict:
    return {
        "cart_id": cart.id,
        "status": cart.status,
        "items": [
            {"variant_id": item.variant_id, "quantity": item.quantity} for item in cart.items
        ],
    }


def _next_step_for(checkout: Checkout) -> str | None:
    """What the caller may do next with this checkout, derived from its
    STORED status rather than only from the policy decision at creation time.

    Bug this fixes: `next_step` used to exist only in the create_checkout
    response. Once a REQUIRES_APPROVAL checkout was approved from the
    dashboard, the checkout really was APPROVED in the database and
    complete_checkout would have succeeded -- but every later read of it
    (get_checkout/refresh_checkout) came back with no next_step at all, so
    the chat UI had nothing to render a pay button from and the flow dead-ended
    after approval. Deriving it from status means any read reflects what is
    actually possible right now.
    """
    if checkout.status in {CheckoutStatus.APPROVED, CheckoutStatus.PAYMENT_FAILED}:
        return "complete_checkout"
    if checkout.status == CheckoutStatus.AWAITING_APPROVAL:
        return "request_purchase_approval"
    # CREATED (policy DENIED it), PAYMENT_PENDING, PAID, EXPIRED, CANCELLED:
    # nothing for the caller to do from here.
    return None


async def _pending_approval_id(session: AsyncSession, checkout_id: str) -> str | None:
    """The id of this checkout's outstanding PENDING approval, if any.

    AWAITING_APPROVAL alone is ambiguous: create_checkout moves a checkout
    there as soon as policy returns REQUIRES_APPROVAL, which happens BEFORE
    request_purchase_approval has created the Approval row. Both states share
    the same checkout status, but they need opposite actions -- one needs the
    approval requested, the other needs a human to decide the existing one.
    Callers use this to tell them apart.
    """
    from agent_commerce.core.types import ApprovalStatus
    from agent_commerce.db.models import Approval

    return await session.scalar(
        select(Approval.id)
        .where(Approval.checkout_id == checkout_id, Approval.status == ApprovalStatus.PENDING)
        .order_by(Approval.created_at.desc())
        .limit(1)
    )


def _serialize_checkout(checkout: Checkout, *, pending_approval_id: str | None = None) -> dict:
    return {
        "checkout_id": checkout.id,
        "status": checkout.status.value,
        "next_step": _next_step_for(checkout),
        # None while AWAITING_APPROVAL means the approval has not been
        # requested yet -- the caller should call request_purchase_approval.
        # A non-None value means a human has to decide it.
        "pending_approval_id": pending_approval_id,
        "currency": checkout.currency,
        "subtotal_amount": money_str(checkout.subtotal_amount),
        "tax_amount": money_str(checkout.tax_amount),
        "shipping_amount": money_str(checkout.shipping_amount),
        "total_amount": money_str(checkout.total_amount),
        "line_items": checkout.line_items_snapshot,
        "fingerprint": checkout.fingerprint,
        "category": checkout.category,
        "expires_at": checkout.expires_at.isoformat() if checkout.expires_at else None,
    }


def _serialize_order(order: Order) -> dict:
    return {
        "order_id": order.id,
        "status": order.status.value,
        "total_amount": money_str(order.total_amount),
        "currency": order.currency,
        "shopify_order_id": order.shopify_order_id,
        "checkout_id": order.checkout_id,
    }


def _serialize_payment(payment: Payment) -> dict:
    return {
        "payment_id": payment.id,
        "checkout_id": payment.checkout_id,
        "status": payment.status.value,
        "razorpay_order_id": payment.razorpay_order_id,
        "razorpay_payment_id": payment.razorpay_payment_id,
        "amount_minor_units": payment.amount_minor_units,
        "currency": payment.currency,
        "failure_reason": payment.failure_reason,
    }


# ---------------------------------------------------------------------------
# Handlers
# ---------------------------------------------------------------------------


async def _h_search_catalog(session, shopify, razorpay, config, ctx, args) -> dict:
    products = await catalog_svc.search_catalog(
        session,
        shopify,
        merchant_id=ctx.merchant_id,
        query=args.query,
        category=args.category,
        max_price=args.max_price,
        limit=args.limit,
    )
    await audit_record(
        session,
        request_id=ctx.request_id,
        session_id=ctx.session_id,
        user_id=ctx.user_id,
        agent_id=ctx.agent_id,
        merchant_id=ctx.merchant_id,
        source="mcp",
        action=audit_events.TOOL_SEARCH_CATALOG,
        result="success",
        metadata={"query": args.query, "category": args.category, "result_count": len(products)},
    )
    return {"products": products}


async def _h_get_product(session, shopify, razorpay, config, ctx, args) -> dict:
    product = await catalog_svc.get_product(session, shopify, merchant_id=ctx.merchant_id, product_id=args.product_id)
    if product is None:
        raise NotFoundError(f"product {args.product_id} not found", product_id=args.product_id)
    await audit_record(
        session,
        request_id=ctx.request_id,
        session_id=ctx.session_id,
        user_id=ctx.user_id,
        agent_id=ctx.agent_id,
        merchant_id=ctx.merchant_id,
        source="mcp",
        action=audit_events.TOOL_GET_PRODUCT,
        resource_type="product",
        resource_id=args.product_id,
        result="success",
    )
    return product


async def _h_get_inventory(session, shopify, razorpay, config, ctx, args) -> dict:
    quantity = await inventory_svc.get_inventory(session, shopify, variant_id=args.variant_id)
    await audit_record(
        session,
        request_id=ctx.request_id,
        session_id=ctx.session_id,
        user_id=ctx.user_id,
        agent_id=ctx.agent_id,
        merchant_id=ctx.merchant_id,
        source="mcp",
        action=_fallback_action("get_inventory"),
        resource_type="variant",
        resource_id=args.variant_id,
        result="success",
    )
    return {"variant_id": args.variant_id, "quantity": quantity}


async def _h_create_cart(session, shopify, razorpay, config, ctx, args) -> dict:
    lines = [{"variant_id": line.variant_id, "quantity": line.quantity} for line in args.lines]
    cart = await cart_svc.create_cart(session, ctx, lines=lines)
    await audit_record(
        session,
        request_id=ctx.request_id,
        session_id=ctx.session_id,
        user_id=ctx.user_id,
        agent_id=ctx.agent_id,
        merchant_id=ctx.merchant_id,
        source="mcp",
        action=audit_events.CART_CREATED,
        resource_type="cart",
        resource_id=cart.id,
        result="success",
    )
    return _serialize_cart(cart)


async def _h_get_cart(session, shopify, razorpay, config, ctx, args) -> dict:
    cart = await cart_svc.get_cart(session, ctx, cart_id=args.cart_id)
    await audit_record(
        session,
        request_id=ctx.request_id,
        session_id=ctx.session_id,
        user_id=ctx.user_id,
        agent_id=ctx.agent_id,
        merchant_id=ctx.merchant_id,
        source="mcp",
        action=_fallback_action("get_cart"),
        resource_type="cart",
        resource_id=cart.id,
        result="success",
    )
    return _serialize_cart(cart)


async def _h_get_active_cart(session, shopify, razorpay, config, ctx, args) -> dict:
    """Cart discovery for a client with no cart_id in context. Returns
    cart_id: None rather than raising when there is no active cart, so a
    fresh conversation gets a usable answer instead of an error it has to
    interpret."""
    cart = await cart_svc.get_active_cart(session, ctx)
    await audit_record(
        session,
        request_id=ctx.request_id,
        session_id=ctx.session_id,
        user_id=ctx.user_id,
        agent_id=ctx.agent_id,
        merchant_id=ctx.merchant_id,
        source="mcp",
        action=_fallback_action("get_active_cart"),
        resource_type="cart" if cart else None,
        resource_id=cart.id if cart else None,
        result="success",
    )
    if cart is None:
        return {"cart_id": None, "items": [], "next_step": "create_cart"}
    return _serialize_cart(cart)


async def _h_add_to_cart(session, shopify, razorpay, config, ctx, args) -> dict:
    lines = [{"variant_id": line.variant_id, "quantity": line.quantity} for line in args.lines]
    cart = await cart_svc.add_to_cart(session, ctx, cart_id=args.cart_id, lines=lines)
    await audit_record(
        session,
        request_id=ctx.request_id,
        session_id=ctx.session_id,
        user_id=ctx.user_id,
        agent_id=ctx.agent_id,
        merchant_id=ctx.merchant_id,
        source="mcp",
        action=audit_events.CART_UPDATED,
        resource_type="cart",
        resource_id=cart.id,
        result="success",
    )
    return _serialize_cart(cart)


async def _h_remove_from_cart(session, shopify, razorpay, config, ctx, args) -> dict:
    cart = await cart_svc.remove_from_cart(session, ctx, cart_id=args.cart_id, variant_ids=args.variant_ids)
    await audit_record(
        session,
        request_id=ctx.request_id,
        session_id=ctx.session_id,
        user_id=ctx.user_id,
        agent_id=ctx.agent_id,
        merchant_id=ctx.merchant_id,
        source="mcp",
        action=audit_events.CART_UPDATED,
        resource_type="cart",
        resource_id=cart.id,
        result="success",
    )
    return _serialize_cart(cart)


async def _h_update_cart(session, shopify, razorpay, config, ctx, args) -> dict:
    lines = [{"variant_id": line.variant_id, "quantity": line.quantity} for line in args.lines]
    cart = await cart_svc.update_cart(session, ctx, cart_id=args.cart_id, lines=lines)
    await audit_record(
        session,
        request_id=ctx.request_id,
        session_id=ctx.session_id,
        user_id=ctx.user_id,
        agent_id=ctx.agent_id,
        merchant_id=ctx.merchant_id,
        source="mcp",
        action=audit_events.CART_UPDATED,
        resource_type="cart",
        resource_id=cart.id,
        result="success",
    )
    return _serialize_cart(cart)


async def _h_create_checkout(session, shopify, razorpay, config, ctx, args) -> dict:
    checkout = await checkout_svc.create_checkout(session, shopify, config, ctx, cart_id=args.cart_id)
    await audit_record(
        session,
        request_id=ctx.request_id,
        session_id=ctx.session_id,
        user_id=ctx.user_id,
        agent_id=ctx.agent_id,
        merchant_id=ctx.merchant_id,
        source="mcp",
        action=audit_events.CHECKOUT_CREATED,
        resource_type="checkout",
        resource_id=checkout.id,
        result="success",
        metadata={"total_amount": money_str(checkout.total_amount), "currency": checkout.currency},
    )

    policy_result = await checkout_svc.evaluate_and_maybe_require_approval(session, ctx, checkout=checkout)
    await audit_record(
        session,
        request_id=ctx.request_id,
        session_id=ctx.session_id,
        user_id=ctx.user_id,
        agent_id=ctx.agent_id,
        merchant_id=ctx.merchant_id,
        source="mcp",
        action=audit_events.POLICY_EVALUATED,
        resource_type="checkout",
        resource_id=checkout.id,
        policy_version=policy_result.policy_version,
        policy_decision=policy_result.decision.value,
        result="success" if not policy_result.denied else "denied",
    )

    decision_record = build_decision_record(
        result=policy_result, action="create_checkout", amount=checkout.total_amount, currency=checkout.currency
    )
    # `next_step` comes from _serialize_checkout's _next_step_for(), which
    # reads the status evaluate_and_maybe_require_approval just transitioned
    # the checkout to -- ALLOW -> APPROVED -> "complete_checkout",
    # REQUIRES_APPROVAL -> AWAITING_APPROVAL -> "request_purchase_approval",
    # DENY -> left CREATED -> None. Deriving it in one place keeps a later
    # read of the same checkout from disagreeing with this response.
    output = _serialize_checkout(
        checkout, pending_approval_id=await _pending_approval_id(session, checkout.id)
    )
    output["decision_record"] = decision_record
    return output


async def _h_get_checkout(session, shopify, razorpay, config, ctx, args) -> dict:
    checkout = await checkout_svc.get_checkout(session, ctx, checkout_id=args.checkout_id)
    await audit_record(
        session,
        request_id=ctx.request_id,
        session_id=ctx.session_id,
        user_id=ctx.user_id,
        agent_id=ctx.agent_id,
        merchant_id=ctx.merchant_id,
        source="mcp",
        action=_fallback_action("get_checkout"),
        resource_type="checkout",
        resource_id=checkout.id,
        result="success",
    )
    return _serialize_checkout(
        checkout, pending_approval_id=await _pending_approval_id(session, checkout.id)
    )


async def _h_refresh_checkout(session, shopify, razorpay, config, ctx, args) -> dict:
    before = await checkout_svc.get_checkout(session, ctx, checkout_id=args.checkout_id)
    previous_total = before.total_amount
    checkout = await checkout_svc.refresh_checkout(session, shopify, ctx, checkout_id=args.checkout_id)
    await audit_record(
        session,
        request_id=ctx.request_id,
        session_id=ctx.session_id,
        user_id=ctx.user_id,
        agent_id=ctx.agent_id,
        merchant_id=ctx.merchant_id,
        source="mcp",
        action=_fallback_action("refresh_checkout"),
        resource_type="checkout",
        resource_id=checkout.id,
        result="success",
        metadata={"previous_total": money_str(previous_total), "current_total": money_str(checkout.total_amount)},
    )
    output = _serialize_checkout(
        checkout, pending_approval_id=await _pending_approval_id(session, checkout.id)
    )
    output["price_changed"] = previous_total != checkout.total_amount
    return output


async def _h_request_purchase_approval(session, shopify, razorpay, config, ctx, args) -> dict:
    checkout = await checkout_svc.get_checkout(session, ctx, checkout_id=args.checkout_id)
    policy_result = await checkout_svc.evaluate_and_maybe_require_approval(session, ctx, checkout=checkout)
    decision_record = build_decision_record(
        result=policy_result, action="request_purchase_approval", amount=checkout.total_amount, currency=checkout.currency
    )

    if policy_result.decision == PolicyDecision.REQUIRES_APPROVAL:
        approval = await checkout_svc.create_approval_request(session, ctx, checkout=checkout, policy_result=policy_result)
        await audit_record(
            session,
            request_id=ctx.request_id,
            session_id=ctx.session_id,
            user_id=ctx.user_id,
            agent_id=ctx.agent_id,
            merchant_id=ctx.merchant_id,
            source="mcp",
            action=audit_events.APPROVAL_REQUESTED,
            resource_type="approval",
            resource_id=approval.id,
            approval_id=approval.id,
            policy_version=policy_result.policy_version,
            policy_decision=policy_result.decision.value,
            result="success",
        )
        return {
            "approval_id": approval.id,
            "status": "pending",
            "amount": money_str(approval.amount),
            "currency": approval.currency,
            "decision_record": decision_record,
        }

    return {"approval_id": None, "status": policy_result.decision.value.lower(), "decision_record": decision_record}


async def _h_complete_checkout(session, shopify, razorpay, config, ctx, args) -> dict:
    checkout = await checkout_svc.get_checkout(session, ctx, checkout_id=args.checkout_id)

    if checkout.status not in {CheckoutStatus.APPROVED, CheckoutStatus.PAYMENT_FAILED}:
        raise ApprovalRequiredError(
            f"checkout {checkout.id} is {checkout.status.value}; it must be APPROVED before payment can be attempted",
            checkout_id=checkout.id,
            current_status=checkout.status.value,
        )

    if checkout.expires_at is not None and checkout.expires_at < datetime.now(UTC):
        checkout_svc.transition_checkout(checkout, CheckoutStatus.EXPIRED)
        await session.flush()
        raise ApprovalRequiredError(
            f"checkout {checkout.id} has expired; create a new checkout to continue",
            checkout_id=checkout.id,
        )

    # Raises ApprovalInvalidatedError if an existing approval no longer matches
    # the live checkout fingerprint (prompt.md s21/s30 stale-checkout scenario).
    await checkout_svc.verify_approval_for_payment(session, checkout=checkout)

    # Idempotency key includes the attempt number (count of prior Payment rows
    # for this checkout), not just checkout_id+fingerprint: a retry after a
    # PAYMENT_FAILED attempt must get a NEW key so it creates a fresh Razorpay
    # order (prompt.md s29 "offer retry when safe"), while two requests racing
    # on the SAME attempt must get the SAME key so they dedupe instead of
    # double-charging. See razorpay/payments.py:count_payments_for_checkout.
    attempt_number = await razorpay_payments_svc.count_payments_for_checkout(session, checkout_id=checkout.id)
    idempotency_key = f"{checkout.id}:{attempt_number}"
    request_hash = hash_payload({"checkout_id": checkout.id, "fingerprint": checkout.fingerprint, "attempt": attempt_number})
    async with idempotent(session, scope="complete_checkout", key=idempotency_key, request_hash=request_hash) as handle:
        if handle.is_replay:
            return handle.response_snapshot

        amount_minor = Money(checkout.total_amount, Currency(checkout.currency)).to_minor_units()
        rp_order = await razorpay_orders_svc.create_razorpay_order_for_checkout(
            session,
            razorpay,
            checkout_id=checkout.id,
            amount_minor_units=amount_minor,
            currency=checkout.currency,
            notes={"checkout_id": checkout.id, "user_id": ctx.user_id, "merchant_id": ctx.merchant_id},
        )
        payment = await razorpay_payments_svc.create_pending_payment(
            session,
            checkout_id=checkout.id,
            razorpay_order_id=rp_order.id,
            amount_minor_units=amount_minor,
            currency=checkout.currency,
        )
        checkout_svc.transition_checkout(checkout, CheckoutStatus.PAYMENT_PENDING)

        existing_order = await orders_svc.get_order_for_checkout(session, checkout_id=checkout.id)
        if existing_order is None:
            await orders_svc.create_pending_order(session, checkout=checkout)
        await session.flush()

        await audit_record(
            session,
            request_id=ctx.request_id,
            session_id=ctx.session_id,
            user_id=ctx.user_id,
            agent_id=ctx.agent_id,
            merchant_id=ctx.merchant_id,
            source="mcp",
            action=audit_events.RAZORPAY_ORDER_CREATED,
            resource_type="checkout",
            resource_id=checkout.id,
            razorpay_order_id=rp_order.id,
            result="success",
        )
        await audit_record(
            session,
            request_id=ctx.request_id,
            session_id=ctx.session_id,
            user_id=ctx.user_id,
            agent_id=ctx.agent_id,
            merchant_id=ctx.merchant_id,
            source="mcp",
            action=audit_events.PAYMENT_PENDING,
            # resource_id anchors to the checkout (not payment.id) so this event
            # appears in audit.ledger.list_for_transaction(resource_id=checkout_id)
            # -- the same convention CHECKOUT_CREATED/RAZORPAY_ORDER_CREATED/
            # PAYMENT_RECONCILED/ORDER_CONFIRMED already follow; payment.id is
            # still recoverable via metadata.
            resource_type="checkout",
            resource_id=checkout.id,
            razorpay_order_id=rp_order.id,
            result="success",
            metadata={"payment_id": payment.id},
        )

        response = {
            "checkout_id": checkout.id,
            "payment_id": payment.id,
            "razorpay_order_id": rp_order.id,
            "razorpay_key_id": config.razorpay.key_id,
            "amount": money_str(checkout.total_amount),
            "currency": checkout.currency,
            "status": "payment_pending",
        }
        handle.response_snapshot = response
    return response


async def _h_get_order(session, shopify, razorpay, config, ctx, args) -> dict:
    order = await orders_svc.get_order(session, ctx, order_id=args.order_id)
    await audit_record(
        session,
        request_id=ctx.request_id,
        session_id=ctx.session_id,
        user_id=ctx.user_id,
        agent_id=ctx.agent_id,
        merchant_id=ctx.merchant_id,
        source="mcp",
        action=audit_events.TOOL_GET_ORDER,
        resource_type="order",
        resource_id=order.id,
        result="success",
    )
    return _serialize_order(order)


async def _h_get_payment_status(session, shopify, razorpay, config, ctx, args) -> dict:
    checkout = await checkout_svc.get_checkout(session, ctx, checkout_id=args.checkout_id)
    payment = await session.scalar(
        select(Payment).where(Payment.checkout_id == checkout.id).order_by(Payment.created_at.desc())
    )

    # Pull-path reconciliation (prompt.md s28): if the payment is still in a
    # non-terminal state, a webhook may simply never have arrived. Rather than
    # report a possibly-stale local status, fetch the live Razorpay state here
    # and apply it through the exact same transition logic the webhook path
    # uses (razorpay/reconciliation.py) -- so the two paths never diverge.
    # Best-effort: if the live fetch itself fails (e.g. transient network
    # issue, or Razorpay unconfigured in demo mode), fall back to the local
    # row rather than failing the whole read.
    if payment is not None and payment.status in {PaymentStatus.CREATED, PaymentStatus.PENDING, PaymentStatus.UNKNOWN}:
        try:
            await reconcile_from_live_fetch(session, razorpay, shopify, payment=payment, request_id=ctx.request_id)
        except AgentCommerceError:
            pass

    await audit_record(
        session,
        request_id=ctx.request_id,
        session_id=ctx.session_id,
        user_id=ctx.user_id,
        agent_id=ctx.agent_id,
        merchant_id=ctx.merchant_id,
        source="mcp",
        action=audit_events.TOOL_GET_PAYMENT_STATUS,
        resource_type="checkout",
        resource_id=checkout.id,
        result="success",
    )
    if payment is None:
        return {"checkout_id": checkout.id, "status": "NO_PAYMENT_ATTEMPTED"}
    return _serialize_payment(payment)


async def _h_get_order_history(session, shopify, razorpay, config, ctx, args) -> dict:
    orders = await orders_svc.get_order_history(session, ctx, limit=args.limit)
    await audit_record(
        session,
        request_id=ctx.request_id,
        session_id=ctx.session_id,
        user_id=ctx.user_id,
        agent_id=ctx.agent_id,
        merchant_id=ctx.merchant_id,
        source="mcp",
        action=_fallback_action("get_order_history"),
        result="success",
        metadata={"result_count": len(orders)},
    )
    return {"orders": [_serialize_order(o) for o in orders]}


async def _h_get_customer_profile(session, shopify, razorpay, config, ctx, args) -> dict:
    from agent_commerce.identity.users import get_user

    user = await get_user(session, ctx.user_id)
    await audit_record(
        session,
        request_id=ctx.request_id,
        session_id=ctx.session_id,
        user_id=ctx.user_id,
        agent_id=ctx.agent_id,
        merchant_id=ctx.merchant_id,
        source="mcp",
        action=_fallback_action("get_customer_profile"),
        result="success",
    )
    return {"user_id": user.id, "email": user.email, "display_name": user.display_name}


def _serialize_approval(approval) -> dict:
    return {
        "approval_id": approval.id,
        "checkout_id": approval.checkout_id,
        "status": approval.status.value.lower(),
        "amount": money_str(approval.amount),
        "currency": approval.currency,
        "reason_codes": list(approval.reason_codes),
        "policy_version": approval.policy_version,
        "created_at": approval.created_at.isoformat(),
        "decided_at": approval.decided_at.isoformat() if approval.decided_at else None,
        "expires_at": approval.expires_at.isoformat() if approval.expires_at else None,
    }


async def _h_list_approvals(session, shopify, razorpay, config, ctx, args) -> dict:
    from agent_commerce.core.types import ApprovalStatus

    status = ApprovalStatus(args.status) if args.status else None
    approvals = await checkout_svc.list_approvals_for_user(session, ctx, status=status, limit=args.limit)
    await audit_record(
        session, request_id=ctx.request_id, session_id=ctx.session_id, user_id=ctx.user_id,
        agent_id=ctx.agent_id, merchant_id=ctx.merchant_id, source="mcp",
        action=_fallback_action("list_approvals"), result="success",
        metadata={"result_count": len(approvals), "status_filter": args.status},
    )
    return {"approvals": [_serialize_approval(a) for a in approvals]}


async def _h_get_policy(session, shopify, razorpay, config, ctx, args) -> dict:
    """Lets an external agent explain *why* a purchase needs approval using
    the real configured numbers, rather than guessing at them."""
    from agent_commerce.policy.engine import build_policy_snapshot, compute_daily_spend

    snapshot = await build_policy_snapshot(
        session, user_id=ctx.user_id, agent_grant_id=ctx.agent_grant_id
    )
    spent_today = await compute_daily_spend(session, user_id=ctx.user_id)
    await audit_record(
        session, request_id=ctx.request_id, session_id=ctx.session_id, user_id=ctx.user_id,
        agent_id=ctx.agent_id, merchant_id=ctx.merchant_id, source="mcp",
        action=_fallback_action("get_policy"), result="success",
        policy_version=snapshot.policy_version,
    )
    return {
        "policy_version": snapshot.policy_version,
        "max_transaction_amount": money_str(snapshot.max_transaction_amount),
        "daily_spend_limit": money_str(snapshot.daily_spend_limit),
        "approval_threshold": money_str(snapshot.approval_threshold),
        "spent_today": money_str(spent_today),
        "allowed_categories": list(snapshot.allowed_categories),
        "blocked_categories": list(snapshot.blocked_categories),
    }


async def _h_decide_approval(session, shopify, razorpay, config, ctx, args) -> dict:
    """Approve/reject from an external MCP client. source="mcp" is passed
    through to the audit ledger so this stays distinguishable from a human
    dashboard decision -- see commerce/checkout.py:decide_approval."""
    approval = await checkout_svc.decide_approval(
        session, ctx, approval_id=args.approval_id, approve=args.approve, source="mcp"
    )
    checkout = await session.get(Checkout, approval.checkout_id)
    result = _serialize_approval(approval)
    # Tell the caller what it may do next, same contract as _serialize_checkout,
    # so an approving client knows payment is now unblocked without guessing.
    result["next_step"] = _next_step_for(checkout) if checkout else None
    return result


async def _h_get_growth_insights(session, shopify, razorpay, config, ctx, args) -> dict:
    insights = await growth_svc.get_growth_insights(session, shopify, ctx, window_days=args.window_days)
    await audit_record(
        session, request_id=ctx.request_id, session_id=ctx.session_id, user_id=ctx.user_id,
        agent_id=ctx.agent_id, merchant_id=ctx.merchant_id, source="mcp",
        action=audit_events.TOOL_GET_GROWTH_INSIGHTS, result="success",
    )
    return insights


async def _h_get_customer_segments(session, shopify, razorpay, config, ctx, args) -> dict:
    segments = await growth_svc.get_customer_segments(session, shopify, ctx)
    await audit_record(
        session, request_id=ctx.request_id, session_id=ctx.session_id, user_id=ctx.user_id,
        agent_id=ctx.agent_id, merchant_id=ctx.merchant_id, source="mcp",
        action=audit_events.TOOL_GET_CUSTOMER_SEGMENTS, result="success",
    )
    return segments


async def _h_propose_campaign(session, shopify, razorpay, config, ctx, args) -> dict:
    target_segment = {}
    if args.target_customer_ids is not None:
        target_segment["customer_ids"] = args.target_customer_ids
    if args.target_min_orders is not None:
        target_segment["min_orders"] = args.target_min_orders
    campaign = await growth_svc.propose_campaign(
        session, ctx,
        campaign_type=CampaignType(args.campaign_type),
        title=args.title,
        rationale=args.rationale,
        target_segment=target_segment,
        discount_percent=args.discount_percent,
    )
    await audit_record(
        session, request_id=ctx.request_id, session_id=ctx.session_id, user_id=ctx.user_id,
        agent_id=ctx.agent_id, merchant_id=ctx.merchant_id, source="mcp",
        action=audit_events.CAMPAIGN_PROPOSED, resource_type="campaign", resource_id=campaign.id,
        result="success",
    )
    return {
        "campaign_id": campaign.id,
        "status": campaign.status.value,
        "title": campaign.title,
        "rationale": campaign.rationale,
    }


async def _h_launch_campaign(session, shopify, razorpay, config, ctx, args) -> dict:
    try:
        campaign = await growth_svc.launch_campaign(session, shopify, ctx, campaign_id=args.campaign_id)
    except AgentCommerceError as exc:
        await audit_record(
            session, request_id=ctx.request_id, session_id=ctx.session_id, user_id=ctx.user_id,
            agent_id=ctx.agent_id, merchant_id=ctx.merchant_id, source="mcp",
            action=audit_events.CAMPAIGN_LAUNCH_FAILED, resource_type="campaign", resource_id=args.campaign_id,
            result="failure", failure_reason=f"{exc.code}: {exc.message}",
        )
        raise
    await audit_record(
        session, request_id=ctx.request_id, session_id=ctx.session_id, user_id=ctx.user_id,
        agent_id=ctx.agent_id, merchant_id=ctx.merchant_id, source="mcp",
        action=audit_events.CAMPAIGN_LAUNCHED, resource_type="campaign", resource_id=campaign.id,
        result="success", metadata={"shopify_discount_code": campaign.shopify_discount_code},
    )
    return {
        "campaign_id": campaign.id,
        "status": campaign.status.value,
        "shopify_discount_code": campaign.shopify_discount_code,
    }


async def _h_seed_synthetic_data(session, shopify, razorpay, config, ctx, args) -> dict:
    result = await growth_svc.seed_synthetic_data(session, shopify, ctx, order_count=args.order_count)
    await audit_record(
        session, request_id=ctx.request_id, session_id=ctx.session_id, user_id=ctx.user_id,
        agent_id=ctx.agent_id, merchant_id=ctx.merchant_id, source="mcp",
        action=audit_events.SYNTHETIC_DATA_SEEDED, result="success", metadata=result,
    )
    return result


async def _h_support_ask(session, shopify, razorpay, config, ctx, args) -> dict:
    # The deterministic support workflow (support/graph.py) classifies, gates,
    # and drafts from grounded KB evidence; support/service.py persists an
    # escalated ticket only under support:write and audits the outcome. The
    # LLM's job here is only to relay `reply` -- tool description says so too.
    result = await support_svc.handle_support_message(
        session,
        ctx,
        message=args.message,
        order_id=args.order_id,
        config=config,
        idempotency_key=args.idempotency_key,
    )
    await audit_record(
        session, request_id=ctx.request_id, session_id=ctx.session_id, user_id=ctx.user_id,
        agent_id=ctx.agent_id, merchant_id=ctx.merchant_id, source="mcp",
        action=audit_events.TOOL_SUPPORT_ASK, result="success",
        metadata={"intent": result.get("intent"), "support_action": result.get("action")},
    )
    return result


async def _h_create_support_ticket(session, shopify, razorpay, config, ctx, args) -> dict:
    ticket = await support_svc.create_support_ticket(
        session,
        ctx,
        message=args.message,
        subject=args.subject,
        intent=args.intent,
        order_id=args.order_id,
        idempotency_key=args.idempotency_key,
    )
    await audit_record(
        session, request_id=ctx.request_id, session_id=ctx.session_id, user_id=ctx.user_id,
        agent_id=ctx.agent_id, merchant_id=ctx.merchant_id, source="mcp",
        action=audit_events.TOOL_CREATE_SUPPORT_TICKET, resource_type="support_ticket",
        resource_id=ticket["ticket_id"], result="success",
    )
    return ticket


async def _h_get_support_ticket(session, shopify, razorpay, config, ctx, args) -> dict:
    ticket = await support_svc.get_support_ticket(session, ctx, ticket_id=args.ticket_id)
    await audit_record(
        session, request_id=ctx.request_id, session_id=ctx.session_id, user_id=ctx.user_id,
        agent_id=ctx.agent_id, merchant_id=ctx.merchant_id, source="mcp",
        action=audit_events.TOOL_GET_SUPPORT_TICKET, resource_type="support_ticket",
        resource_id=args.ticket_id, result="success",
    )
    return ticket


async def _h_list_support_tickets(session, shopify, razorpay, config, ctx, args) -> dict:
    tickets = await support_svc.list_support_tickets(session, ctx, status=args.status, limit=args.limit)
    await audit_record(
        session, request_id=ctx.request_id, session_id=ctx.session_id, user_id=ctx.user_id,
        agent_id=ctx.agent_id, merchant_id=ctx.merchant_id, source="mcp",
        action=audit_events.TOOL_LIST_SUPPORT_TICKETS, result="success",
        metadata={"count": len(tickets)},
    )
    return {"tickets": tickets, "count": len(tickets)}


_HANDLERS: dict[str, Handler] = {
    "search_catalog": _h_search_catalog,
    "get_product": _h_get_product,
    "get_inventory": _h_get_inventory,
    "create_cart": _h_create_cart,
    "get_cart": _h_get_cart,
    "get_active_cart": _h_get_active_cart,
    "add_to_cart": _h_add_to_cart,
    "remove_from_cart": _h_remove_from_cart,
    "update_cart": _h_update_cart,
    "create_checkout": _h_create_checkout,
    "get_checkout": _h_get_checkout,
    "refresh_checkout": _h_refresh_checkout,
    "request_purchase_approval": _h_request_purchase_approval,
    "complete_checkout": _h_complete_checkout,
    "get_order": _h_get_order,
    "get_payment_status": _h_get_payment_status,
    "get_order_history": _h_get_order_history,
    "get_customer_profile": _h_get_customer_profile,
    "list_approvals": _h_list_approvals,
    "get_policy": _h_get_policy,
    "decide_approval": _h_decide_approval,
    "support_ask": _h_support_ask,
    "create_support_ticket": _h_create_support_ticket,
    "get_support_ticket": _h_get_support_ticket,
    "list_support_tickets": _h_list_support_tickets,
    "get_growth_insights": _h_get_growth_insights,
    "get_customer_segments": _h_get_customer_segments,
    "propose_campaign": _h_propose_campaign,
    "launch_campaign": _h_launch_campaign,
    "seed_synthetic_data": _h_seed_synthetic_data,
}


async def execute_tool(
    session: AsyncSession,
    *,
    shopify: ShopifyPort,
    razorpay: RazorpayPort,
    config: AppConfig,
    ctx: RequestContext,
    tool_name: str,
    raw_arguments: dict[str, Any],
) -> dict[str, Any]:
    input_hash = hash_payload(raw_arguments)

    try:
        validated = validate_tool_input(tool_name, raw_arguments)
        meta = get_tool_metadata(tool_name)
    except AgentCommerceError as exc:
        await audit_record(
            session,
            request_id=ctx.request_id,
            session_id=ctx.session_id,
            user_id=ctx.user_id,
            agent_id=ctx.agent_id,
            merchant_id=ctx.merchant_id,
            source="mcp",
            action=audit_events.SECURITY_TOOL_NOT_ALLOWED if exc.code == "tool_not_allowed" else _fallback_action(tool_name),
            input_hash=input_hash,
            result="denied",
            failure_reason=f"{exc.code}: {exc.message}",
            metadata={"tool": tool_name},
        )
        raise

    if meta.scope not in ctx.scopes:
        from agent_commerce.core.errors import ScopeError

        await audit_record(
            session,
            request_id=ctx.request_id,
            session_id=ctx.session_id,
            user_id=ctx.user_id,
            agent_id=ctx.agent_id,
            merchant_id=ctx.merchant_id,
            source="mcp",
            action=audit_events.SECURITY_SCOPE_DENIED,
            input_hash=input_hash,
            result="denied",
            failure_reason=f"missing required scope {meta.scope.value}",
            metadata={"tool": tool_name},
        )
        raise ScopeError(f"missing required scope {meta.scope.value} for tool {tool_name}", tool=tool_name)

    handler = _HANDLERS[tool_name]
    try:
        return await handler(session, shopify, razorpay, config, ctx, validated)
    except AgentCommerceError as exc:
        result_kind = "denied" if isinstance(exc, AuthorizationError) else "failure"
        # OwnershipError gets its own dedicated audit action (prompt.md s56) so
        # a cross-user access attempt is distinguishable in the ledger from an
        # ordinary tool failure, not folded into the generic TOOL_<NAME> event.
        action = audit_events.SECURITY_CROSS_USER_DENIED if isinstance(exc, OwnershipError) else _fallback_action(tool_name)
        await audit_record(
            session,
            request_id=ctx.request_id,
            session_id=ctx.session_id,
            user_id=ctx.user_id,
            agent_id=ctx.agent_id,
            merchant_id=ctx.merchant_id,
            source="mcp",
            action=action,
            input_hash=input_hash,
            result=result_kind,
            failure_reason=f"{exc.code}: {exc.message}",
            metadata={"tool": tool_name},
        )
        raise
