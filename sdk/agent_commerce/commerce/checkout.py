"""Checkout + approval lifecycle. This module is the safety-critical center of
the SDK (prompt.md s20/s21/s25/s26): it is the only place that

  - creates a Shopify Draft Order and snapshots its trusted total/lines,
  - computes/recomputes the checkout fingerprint,
  - calls policy.engine.evaluate_checkout,
  - creates/validates an Approval bound to that fingerprint,
  - transitions Checkout.status through the state machine in core/types.py.

The LLM never reaches any of these functions with a self-reported amount --
every amount here is read from the Checkout row, which was itself populated
from the ShopifyDraftOrderDTO returned by the ShopifyPort.
"""
from __future__ import annotations

from datetime import UTC, datetime, timedelta

from sqlalchemy.ext.asyncio import AsyncSession

from agent_commerce.audit import events as audit_events
from agent_commerce.audit.ledger import record as audit_record
from agent_commerce.commerce.fingerprint import compute_checkout_fingerprint
from agent_commerce.core.errors import (
    ApprovalInvalidatedError,
    InvalidStateTransitionError,
    NotFoundError,
    ValidationError,
)
from agent_commerce.core.ports import ShopifyPort
from agent_commerce.core.result import PolicyResult
from agent_commerce.core.types import (
    CHECKOUT_TRANSITIONS,
    ApprovalStatus,
    CheckoutStatus,
    PolicyDecision,
    RequestContext,
    Scope,
    money_str,
)
from agent_commerce.db.models import Approval, Cart, Checkout, Product, ProductVariant
from agent_commerce.identity.grants import require_ownership, require_scope
from agent_commerce.policy.engine import evaluate_checkout


def _transition(checkout: Checkout, new_status: CheckoutStatus) -> None:
    if new_status == checkout.status:
        return  # idempotent no-op -- e.g. an agent re-calling request_purchase_approval
        # on a checkout that was already auto-ALLOWed (already APPROVED); a genuinely
        # untrusted caller re-asserting the current state is not a state violation.
    allowed = CHECKOUT_TRANSITIONS.get(checkout.status, set())
    if new_status not in allowed:
        raise InvalidStateTransitionError(
            f"cannot transition checkout {checkout.id} from {checkout.status.value} to {new_status.value}",
            checkout_id=checkout.id,
            from_status=checkout.status.value,
            to_status=new_status.value,
        )
    checkout.status = new_status


async def create_checkout(
    session: AsyncSession,
    shopify: ShopifyPort,
    config,
    ctx: RequestContext,
    *,
    cart_id: str,
) -> Checkout:
    """Builds a Shopify Draft Order from the cart's current lines and snapshots
    the resulting trusted total into a new Checkout row. `config` is an
    AppConfig, used only for checkout_ttl_seconds."""
    require_scope(ctx, Scope.CHECKOUT_CREATE)
    cart = await session.get(Cart, cart_id)
    if cart is None:
        raise NotFoundError(f"cart {cart_id} not found", cart_id=cart_id)
    require_ownership(ctx.user_id, resource_user_id=cart.user_id, resource_type="cart", resource_id=cart_id)
    if not cart.items:
        raise ValidationError("cannot create checkout for an empty cart", cart_id=cart_id)

    line_pairs: list[tuple[str, int]] = []
    variants_by_shopify_id: dict[str, ProductVariant] = {}
    category: str | None = None
    for item in cart.items:
        variant = await session.get(ProductVariant, item.variant_id)
        if variant is None:
            raise NotFoundError(f"variant {item.variant_id} not found", variant_id=item.variant_id)
        line_pairs.append((variant.shopify_variant_id, item.quantity))
        variants_by_shopify_id[variant.shopify_variant_id] = variant
        if category is None:
            product = await session.get(Product, variant.product_id)
            category = product.category if product else None

    currency = next(iter(variants_by_shopify_id.values())).currency
    draft = await shopify.create_draft_order(lines=line_pairs, currency=currency)

    line_items_snapshot = []
    for shopify_variant_id, qty in line_pairs:
        variant = variants_by_shopify_id[shopify_variant_id]
        line_items_snapshot.append(
            {
                "variant_id": variant.id,
                "shopify_variant_id": shopify_variant_id,
                "product_id": variant.product_id,
                "quantity": qty,
                "unit_price": money_str(variant.price_amount),
            }
        )

    fingerprint = compute_checkout_fingerprint(
        merchant_id=ctx.merchant_id,
        currency=draft.currency,
        total_amount=draft.total,
        line_items=line_items_snapshot,
    )

    now = datetime.now(UTC)
    checkout = Checkout(
        merchant_id=ctx.merchant_id,
        user_id=ctx.user_id,
        agent_id=ctx.agent_id,
        cart_id=cart.id,
        shopify_draft_order_id=draft.id,
        status=CheckoutStatus.CREATED,
        currency=draft.currency,
        subtotal_amount=draft.subtotal,
        tax_amount=draft.tax,
        shipping_amount=draft.shipping,
        total_amount=draft.total,
        line_items_snapshot=line_items_snapshot,
        fingerprint=fingerprint,
        category=category,
        expires_at=now + timedelta(seconds=getattr(config, "checkout_ttl_seconds", 1800)),
    )
    session.add(checkout)
    await session.flush()
    return checkout


async def _load_owned_checkout(session: AsyncSession, ctx: RequestContext, checkout_id: str) -> Checkout:
    checkout = await session.get(Checkout, checkout_id)
    if checkout is None:
        raise NotFoundError(f"checkout {checkout_id} not found", checkout_id=checkout_id)
    require_ownership(ctx.user_id, resource_user_id=checkout.user_id, resource_type="checkout", resource_id=checkout_id)
    return checkout


async def get_checkout(session: AsyncSession, ctx: RequestContext, *, checkout_id: str) -> Checkout:
    return await _load_owned_checkout(session, ctx, checkout_id)


def recompute_fingerprint(checkout: Checkout) -> str:
    return compute_checkout_fingerprint(
        merchant_id=checkout.merchant_id,
        currency=checkout.currency,
        total_amount=checkout.total_amount,
        line_items=checkout.line_items_snapshot,
    )


async def refresh_checkout(session: AsyncSession, shopify: ShopifyPort, ctx: RequestContext, *, checkout_id: str) -> Checkout:
    """Re-reads the Shopify Draft Order and updates the snapshot/fingerprint if
    price/availability changed server-side (prompt.md s21/s30). Matches returned
    line items back to our variant_id/product_id by shopify_variant_id so the
    snapshot's identity fields are stable even when price changes."""
    checkout = await _load_owned_checkout(session, ctx, checkout_id)
    if checkout.shopify_draft_order_id is None:
        return checkout

    draft = await shopify.get_draft_order(checkout.shopify_draft_order_id)
    if draft is None:
        raise NotFoundError(
            f"shopify draft order {checkout.shopify_draft_order_id} not found", checkout_id=checkout.id
        )

    by_shopify_variant_id = {
        item["shopify_variant_id"]: item for item in checkout.line_items_snapshot
    }
    new_snapshot = []
    for line in draft.line_items:
        shopify_variant_id = line["shopify_variant_id"]
        prior = by_shopify_variant_id.get(shopify_variant_id, {})
        new_snapshot.append(
            {
                "variant_id": prior.get("variant_id"),
                "shopify_variant_id": shopify_variant_id,
                "product_id": prior.get("product_id"),
                "quantity": line["quantity"],
                "unit_price": money_str(line["unit_price"]),
            }
        )

    checkout.subtotal_amount = draft.subtotal
    checkout.tax_amount = draft.tax
    checkout.shipping_amount = draft.shipping
    checkout.total_amount = draft.total
    checkout.line_items_snapshot = new_snapshot
    checkout.fingerprint = compute_checkout_fingerprint(
        merchant_id=checkout.merchant_id,
        currency=checkout.currency,
        total_amount=checkout.total_amount,
        line_items=new_snapshot,
    )
    await session.flush()
    return checkout


async def evaluate_and_maybe_require_approval(
    session: AsyncSession, ctx: RequestContext, *, checkout: Checkout
) -> PolicyResult:
    """Runs the deterministic policy engine against the checkout's trusted total
    and transitions CREATED -> AWAITING_APPROVAL or leaves it CREATED (caller
    transitions to APPROVED for an ALLOW). Raises nothing for DENY/REQUIRES_APPROVAL
    -- those are normal outcomes represented in the returned PolicyResult."""
    result = await evaluate_checkout(
        session,
        checkout=checkout,
        agent_id=ctx.agent_id,
        agent_grant_id=ctx.agent_grant_id,
        scopes=tuple(s.value for s in ctx.scopes),
    )
    if result.decision == PolicyDecision.REQUIRES_APPROVAL:
        _transition(checkout, CheckoutStatus.AWAITING_APPROVAL)
        await session.flush()
    elif result.decision == PolicyDecision.ALLOW:
        _transition(checkout, CheckoutStatus.APPROVED)
        await session.flush()
    return result


async def create_approval_request(
    session: AsyncSession, ctx: RequestContext, *, checkout: Checkout, policy_result: PolicyResult
) -> Approval:
    """Reuses an existing PENDING approval for this checkout+fingerprint rather
    than creating a duplicate -- an agent may call request_purchase_approval
    more than once (e.g. after showing the user the pending state again), and
    without this check each call would add another row to the user's
    Approvals list for what is really one purchase decision."""
    from sqlalchemy import select

    existing = await session.scalar(
        select(Approval).where(
            Approval.checkout_id == checkout.id,
            Approval.status == ApprovalStatus.PENDING,
            Approval.checkout_fingerprint == checkout.fingerprint,
        )
    )
    if existing is not None:
        return existing

    approval = Approval(
        checkout_id=checkout.id,
        user_id=ctx.user_id,
        agent_id=ctx.agent_id,
        merchant_id=ctx.merchant_id,
        status=ApprovalStatus.PENDING,
        checkout_fingerprint=checkout.fingerprint,
        policy_version=policy_result.policy_version,
        amount=checkout.total_amount,
        currency=checkout.currency,
        reason_codes=list(policy_result.reason_codes),
        evidence=[{"field": e.field, "value": e.value} for e in policy_result.evidence],
        expires_at=datetime.now(UTC) + timedelta(seconds=900),
    )
    session.add(approval)
    await session.flush()
    return approval


async def list_approvals_for_user(
    session: AsyncSession, ctx: RequestContext, *, status: ApprovalStatus | None = None, limit: int = 50
) -> list[Approval]:
    """The caller's own approvals, newest first. Scoped to ctx.user_id, so an
    agent acting for one customer can never enumerate another's."""
    from sqlalchemy import select

    query = select(Approval).where(Approval.user_id == ctx.user_id)
    if status is not None:
        query = query.where(Approval.status == status)
    rows = await session.scalars(query.order_by(Approval.created_at.desc()).limit(limit))
    return list(rows)


async def decide_approval(
    session: AsyncSession,
    ctx: RequestContext,
    *,
    approval_id: str,
    approve: bool,
    source: str = "dashboard",
) -> Approval:
    """The user's actual approve/reject decision (prompt.md s31's
    USER_APPROVED/USER_REJECTED audit steps -- this is where they're recorded,
    since this is the only function that ever transitions an Approval out of
    PENDING).

    `source` records WHICH surface decided: "dashboard" when a human clicked
    in the web UI, "mcp" when an external agent client (Claude/ChatGPT) called
    the decide_approval tool under Scope.APPROVAL_DECIDE. That distinction
    matters and must stay visible in the ledger: an MCP-sourced approval can
    be the same agent that proposed the purchase approving its own request,
    which is a materially weaker guarantee than a human deciding in a surface
    the agent cannot reach. Ownership and the stale-fingerprint check below
    still apply identically on both paths."""
    approval = await session.get(Approval, approval_id)
    if approval is None:
        raise NotFoundError(f"approval {approval_id} not found", approval_id=approval_id)
    require_ownership(ctx.user_id, resource_user_id=approval.user_id, resource_type="approval", resource_id=approval_id)
    if approval.status != ApprovalStatus.PENDING:
        raise InvalidStateTransitionError(
            f"approval {approval_id} is already {approval.status.value}", approval_id=approval_id
        )
    if approval.expires_at is not None and approval.expires_at < datetime.now(UTC):
        approval.status = ApprovalStatus.INVALIDATED
        approval.decided_at = datetime.now(UTC)
        await session.flush()
        await audit_record(
            session, request_id=ctx.request_id, session_id=ctx.session_id, user_id=ctx.user_id,
            agent_id=ctx.agent_id, merchant_id=ctx.merchant_id, source=source,
            action=audit_events.APPROVAL_INVALIDATED, resource_type="checkout",
            resource_id=approval.checkout_id, approval_id=approval.id, result="denied",
            failure_reason="approval expired",
        )
        raise ApprovalInvalidatedError(
            "This approval request has expired; a new approval is required",
            checkout_id=approval.checkout_id,
            approval_id=approval_id,
        )

    checkout = await session.get(Checkout, approval.checkout_id)
    current_fp = recompute_fingerprint(checkout)
    if current_fp != approval.checkout_fingerprint:
        approval.status = ApprovalStatus.INVALIDATED
        approval.decided_at = datetime.now(UTC)
        await session.flush()
        await audit_record(
            session, request_id=ctx.request_id, session_id=ctx.session_id, user_id=ctx.user_id,
            agent_id=ctx.agent_id, merchant_id=ctx.merchant_id, source=source,
            action=audit_events.APPROVAL_INVALIDATED, resource_type="checkout",
            resource_id=checkout.id, approval_id=approval.id, result="denied",
            failure_reason="checkout fingerprint changed since approval was requested",
        )
        raise ApprovalInvalidatedError(
            "checkout state changed since this approval was requested; a new approval is required",
            checkout_id=checkout.id,
            approved_fingerprint=approval.checkout_fingerprint,
            current_fingerprint=current_fp,
        )

    approval.status = ApprovalStatus.APPROVED if approve else ApprovalStatus.REJECTED
    approval.decided_at = datetime.now(UTC)
    if approve:
        _transition(checkout, CheckoutStatus.APPROVED)
    else:
        _transition(checkout, CheckoutStatus.CANCELLED)
    await session.flush()
    await audit_record(
        session, request_id=ctx.request_id, session_id=ctx.session_id, user_id=ctx.user_id,
        agent_id=ctx.agent_id, merchant_id=ctx.merchant_id, source=source,
        action=audit_events.USER_APPROVED if approve else audit_events.USER_REJECTED,
        resource_type="checkout", resource_id=checkout.id, approval_id=approval.id, result="success",
    )
    return approval


async def verify_approval_for_payment(session: AsyncSession, *, checkout: Checkout) -> Approval | None:
    """Called immediately before creating the Razorpay order. Recomputes the
    fingerprint one final time; if the checkout was approved autonomously
    (ALLOW, no Approval row) this returns None and the caller proceeds -- if an
    Approval row exists, it MUST still match the live fingerprint or payment is
    blocked (prompt.md s21 stale-checkout scenario)."""
    from sqlalchemy import select

    approval = await session.scalar(
        select(Approval)
        .where(Approval.checkout_id == checkout.id, Approval.status == ApprovalStatus.APPROVED)
        .order_by(Approval.decided_at.desc())
    )
    if approval is None:
        return None
    current_fp = recompute_fingerprint(checkout)
    if current_fp != approval.checkout_fingerprint:
        approval.status = ApprovalStatus.INVALIDATED
        await session.flush()
        raise ApprovalInvalidatedError(
            "The price changed after you approved the purchase. Your previous approval is no longer valid.",
            checkout_id=checkout.id,
            approved_fingerprint=approval.checkout_fingerprint,
            current_fingerprint=current_fp,
        )
    return approval


def transition_checkout(checkout: Checkout, new_status: CheckoutStatus) -> None:
    _transition(checkout, new_status)
