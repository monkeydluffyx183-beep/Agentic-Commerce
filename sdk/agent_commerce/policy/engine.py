"""Policy engine entrypoint: loads trusted state from the database and calls the
deterministic evaluator. This is the ONLY function commerce/checkout.py and
mcp/tools.py should call for a purchase decision -- never construct a
PolicyContext by hand outside this module, and never let a caller pass in an
amount/category that didn't come from the Checkout row itself (prompt.md s20).
"""
from __future__ import annotations

from datetime import UTC
from decimal import Decimal

from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from agent_commerce.core.errors import NotFoundError
from agent_commerce.core.result import PolicyResult
from agent_commerce.core.types import PaymentStatus
from agent_commerce.db.models import AgentGrant, Checkout, Order, Payment, Policy
from agent_commerce.policy.evaluator import evaluate_purchase
from agent_commerce.policy.models import PolicyContext, PolicySnapshot


async def get_active_policy(session: AsyncSession, user_id: str) -> Policy:
    policy = await session.scalar(
        select(Policy).where(Policy.user_id == user_id, Policy.is_active.is_(True))
    )
    if policy is None:
        raise NotFoundError(f"no active policy for user {user_id}", user_id=user_id)
    return policy


def _tighter(grant_value: Decimal | None, policy_value: Decimal) -> Decimal:
    """Grant overrides may only tighten a limit, never loosen it."""
    if grant_value is None:
        return policy_value
    return min(grant_value, policy_value)


async def build_policy_snapshot(session: AsyncSession, *, user_id: str, agent_grant_id: str) -> PolicySnapshot:
    policy = await get_active_policy(session, user_id)
    grant = await session.get(AgentGrant, agent_grant_id)
    if grant is None:
        raise NotFoundError(f"agent grant {agent_grant_id} not found", agent_grant_id=agent_grant_id)

    allowed = set(policy.allowed_categories or [])
    if grant.allowed_categories:
        # Grant can narrow the allowed set further (intersection), never widen it.
        allowed = allowed & set(grant.allowed_categories) if allowed else set(grant.allowed_categories)
    blocked = set(policy.blocked_categories or []) | set(grant.blocked_categories or [])

    return PolicySnapshot(
        policy_version=policy.version,
        max_transaction_amount=_tighter(grant.max_transaction_amount, policy.max_transaction_amount),
        daily_spend_limit=_tighter(grant.daily_spend_limit, policy.daily_spend_limit),
        approval_threshold=_tighter(grant.approval_threshold, policy.approval_threshold),
        allowed_categories=tuple(sorted(allowed)),
        blocked_categories=tuple(sorted(blocked)),
        require_approval_for_new_merchant=policy.require_approval_for_new_merchant,
    )


async def compute_daily_spend(session: AsyncSession, *, user_id: str) -> Decimal:
    """Sum of CAPTURED payments for this user since midnight UTC today. Real
    aggregate query against trusted Payment rows -- never derived from LLM claims."""
    from datetime import datetime

    start_of_day = datetime.now(UTC).replace(hour=0, minute=0, second=0, microsecond=0)
    total = await session.scalar(
        select(func.coalesce(func.sum(Order.total_amount), Decimal("0")))
        .join(Checkout, Checkout.id == Order.checkout_id)
        .join(Payment, Payment.checkout_id == Checkout.id)
        .where(
            Order.user_id == user_id,
            Payment.status == PaymentStatus.CAPTURED,
            Order.created_at >= start_of_day,
        )
    )
    return Decimal(total or 0)


async def has_prior_order_with_merchant(session: AsyncSession, *, user_id: str, merchant_id: str) -> bool:
    existing = await session.scalar(
        select(Order.id).where(Order.user_id == user_id, Order.merchant_id == merchant_id).limit(1)
    )
    return existing is not None


async def evaluate_checkout(
    session: AsyncSession, *, checkout: Checkout, agent_id: str, agent_grant_id: str, scopes: tuple[str, ...]
) -> PolicyResult:
    """The single call site every purchase-authorization path must use. Pulls the
    amount/currency/category straight off the `checkout` row -- the caller cannot
    influence the evaluated amount, only which checkout_id to evaluate."""
    snapshot = await build_policy_snapshot(session, user_id=checkout.user_id, agent_grant_id=agent_grant_id)
    daily_spend = await compute_daily_spend(session, user_id=checkout.user_id)
    is_new_merchant = not await has_prior_order_with_merchant(
        session, user_id=checkout.user_id, merchant_id=checkout.merchant_id
    )

    inventory_qty: int | None = None
    quantity_requested = 1
    if checkout.line_items_snapshot:
        first = checkout.line_items_snapshot[0]
        quantity_requested = int(first.get("quantity", 1))
        variant_id = first.get("variant_id")
        if variant_id:
            from agent_commerce.db.models import ProductVariant

            variant = await session.get(ProductVariant, variant_id)
            if variant is not None and variant.inventory_tracked:
                # Only a TRACKED variant has a meaningful count. Shopify reports
                # inventoryQuantity 0 for untracked items even though they are
                # freely sellable, so reading that 0 denied legitimate purchases
                # ("The Inventory Not Tracked Snowboard" -> INSUFFICIENT_INVENTORY).
                # Leaving this None makes rule_inventory_available skip the check,
                # which is exactly what its `is not None` guard is for.
                inventory_qty = variant.inventory_quantity

    ctx = PolicyContext(
        user_id=checkout.user_id,
        agent_id=agent_id,
        merchant_id=checkout.merchant_id,
        checkout_id=checkout.id,
        amount=checkout.total_amount,
        currency=checkout.currency,
        category=checkout.category,
        inventory_quantity=inventory_qty,
        is_new_merchant_for_user=is_new_merchant,
        daily_spend_so_far=daily_spend,
        scopes=scopes,
        snapshot=snapshot,
    )
    return evaluate_purchase(ctx, requested_quantity=quantity_requested)
