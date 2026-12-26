"""Growth/revenue insights and campaign lifecycle for the merchant-companion
agent (an admin-facing persona distinct from the shopper-facing agent the
rest of commerce/* serves).

Three concerns, kept as separate functions rather than one "do everything"
call so each has one clear trust boundary:

  - get_growth_insights / get_customer_segments: read-only, computed directly
    from ShopifyPort.list_orders/list_customers -- never invents a number
    that didn't come back from a tool call.
  - propose_campaign: the agent's creative step. Writes a Campaign row with
    status=DRAFT. Never touches Shopify.
  - launch_campaign: the ONLY function that mutates Shopify (creates a real
    discount code). Only operates on a Campaign already ADMIN_APPROVED by a
    human via commerce/growth.py:decide_campaign -- mirrors how
    commerce/checkout.py:complete_checkout only pays a checkout an Approval
    already covers.
"""
from __future__ import annotations

from datetime import UTC, datetime, timedelta
from decimal import Decimal

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from agent_commerce.core.errors import (
    AuthorizationError,
    InvalidStateTransitionError,
    NotFoundError,
    ValidationError,
)
from agent_commerce.core.ports import ShopifyPort
from agent_commerce.core.types import (
    CAMPAIGN_DELETABLE_STATUSES,
    CAMPAIGN_TRANSITIONS,
    CampaignStatus,
    CampaignType,
    RequestContext,
    Scope,
    money_str,
)
from agent_commerce.db.models import Campaign, MetricsSnapshot
from agent_commerce.identity.grants import require_scope

SYNTHETIC_DATA_TAG = "acs-synthetic"

# A customer with at least this many orders in the lookback window counts as
# "loyal" for segmentation purposes. A plain, stated threshold rather than a
# model-invented one, so the agent's segment claim is always reproducible.
LOYAL_CUSTOMER_MIN_ORDERS = 2


def _transition(campaign: Campaign, new_status: CampaignStatus) -> None:
    if new_status == campaign.status:
        return
    allowed = CAMPAIGN_TRANSITIONS.get(campaign.status, set())
    if new_status not in allowed:
        raise InvalidStateTransitionError(
            f"cannot transition campaign {campaign.id} from {campaign.status.value} to {new_status.value}",
            campaign_id=campaign.id,
            from_status=campaign.status.value,
            to_status=new_status.value,
        )
    campaign.status = new_status


async def get_growth_insights(
    session: AsyncSession,
    shopify: ShopifyPort,
    ctx: RequestContext,
    *,
    window_days: int = 30,
) -> dict:
    """Revenue/order-count/AOV for the last `window_days` vs. the
    `window_days` before that -- the only two numbers ever compared, so a
    "growth" claim is always this-period-vs-prior-period, never an
    unfounded absolute claim."""
    require_scope(ctx, Scope.ANALYTICS_READ)
    now = datetime.now(UTC)
    prior_start = now - timedelta(days=window_days * 2)

    orders = await shopify.list_orders(since=prior_start.isoformat(), limit=250)
    current_cutoff = (now - timedelta(days=window_days)).isoformat()

    current = [o for o in orders if (o.created_at or "") >= current_cutoff]
    prior = [o for o in orders if (o.created_at or "") < current_cutoff]

    def _summary(rows) -> dict:
        revenue = sum((o.total for o in rows), Decimal("0"))
        count = len(rows)
        aov = (revenue / count) if count else Decimal("0")
        return {"revenue": money_str(revenue), "order_count": count, "aov": money_str(aov)}

    return {
        "window_days": window_days,
        "current_period": _summary(current),
        "prior_period": _summary(prior),
    }


async def get_customer_segments(
    session: AsyncSession, shopify: ShopifyPort, ctx: RequestContext
) -> dict:
    """Segments customers by repeat-purchase behavior. `loyal` is every
    customer with >= LOYAL_CUSTOMER_MIN_ORDERS -- the only definition used,
    stated here so an agent's "loyal customers" claim is always this exact
    rule, never a model-invented threshold."""
    require_scope(ctx, Scope.ANALYTICS_READ)
    customers = await shopify.list_customers(limit=250)
    loyal = [c for c in customers if c.orders_count >= LOYAL_CUSTOMER_MIN_ORDERS]
    return {
        "total_customers": len(customers),
        "loyal_customer_count": len(loyal),
        "loyal_customer_min_orders": LOYAL_CUSTOMER_MIN_ORDERS,
        "loyal_customers": [
            {
                "customer_id": c.id,
                "email": c.email,
                "display_name": c.display_name,
                "orders_count": c.orders_count,
                "total_spent": money_str(c.total_spent),
            }
            for c in loyal
        ],
    }


async def propose_campaign(
    session: AsyncSession,
    ctx: RequestContext,
    *,
    campaign_type: CampaignType,
    title: str,
    rationale: str,
    target_segment: dict,
    discount_percent: Decimal | None = None,
) -> Campaign:
    """Writes a DRAFT campaign. Never calls Shopify -- see module docstring."""
    require_scope(ctx, Scope.ANALYTICS_READ)
    if discount_percent is not None and not (Decimal("0") < discount_percent <= Decimal("100")):
        raise ValidationError("discount_percent must be between 0 and 100", discount_percent=str(discount_percent))

    campaign = Campaign(
        merchant_id=ctx.merchant_id,
        created_by_agent_id=ctx.agent_id,
        type=campaign_type,
        status=CampaignStatus.DRAFT,
        title=title,
        rationale=rationale,
        target_segment=target_segment,
        discount_percent=discount_percent,
    )
    session.add(campaign)
    await session.flush()
    return campaign


async def _load_campaign(session: AsyncSession, campaign_id: str) -> Campaign:
    campaign = await session.get(Campaign, campaign_id)
    if campaign is None:
        raise NotFoundError(f"campaign {campaign_id} not found", campaign_id=campaign_id)
    return campaign


async def decide_campaign(
    session: AsyncSession, *, campaign_id: str, approve: bool, decided_by_user_id: str
) -> Campaign:
    """The admin's approve/reject decision. Called only from the dashboard
    (api/app/routes/growth.py) -- there is deliberately no MCP tool that can
    move a campaign out of DRAFT, mirroring how only a human decides an
    Approval for a payment."""
    campaign = await _load_campaign(session, campaign_id)
    if campaign.status != CampaignStatus.DRAFT:
        raise InvalidStateTransitionError(
            f"campaign {campaign_id} is already {campaign.status.value}", campaign_id=campaign_id
        )
    _transition(campaign, CampaignStatus.ADMIN_APPROVED if approve else CampaignStatus.REJECTED)
    campaign.approved_by_user_id = decided_by_user_id
    campaign.decided_at = datetime.now(UTC)
    await session.flush()
    return campaign


async def launch_campaign(
    session: AsyncSession, shopify: ShopifyPort, ctx: RequestContext, *, campaign_id: str
) -> Campaign:
    """The only function that mutates Shopify for a campaign. Requires
    Scope.CAMPAIGN_WRITE AND that the campaign has already reached
    ADMIN_APPROVED -- neither condition alone is sufficient, matching
    complete_checkout's "policy AND approval" double gate for payments."""
    require_scope(ctx, Scope.CAMPAIGN_WRITE)
    campaign = await _load_campaign(session, campaign_id)
    if campaign.merchant_id != ctx.merchant_id:
        raise AuthorizationError(
            f"campaign {campaign_id} does not belong to merchant {ctx.merchant_id}", campaign_id=campaign_id
        )
    if campaign.status != CampaignStatus.ADMIN_APPROVED:
        raise InvalidStateTransitionError(
            f"campaign {campaign_id} must be admin_approved before it can be launched "
            f"(current status: {campaign.status.value})",
            campaign_id=campaign_id,
        )

    customer_ids = (campaign.target_segment or {}).get("customer_ids") or None
    code = f"{campaign.type.value.upper()}-{campaign.id[:8].upper()}"
    try:
        discount = await shopify.create_discount_code(
            title=campaign.title,
            code=code,
            percentage=campaign.discount_percent or Decimal("0"),
            customer_ids=customer_ids,
        )
    except Exception as exc:  # noqa: BLE001 -- surfaced via campaign.failure_reason, not swallowed
        _transition(campaign, CampaignStatus.FAILED)
        campaign.failure_reason = str(exc)
        await session.flush()
        raise

    _transition(campaign, CampaignStatus.ACTIVE)
    campaign.shopify_discount_code = discount.code
    campaign.shopify_discount_id = discount.id
    campaign.launched_at = datetime.now(UTC)
    await session.flush()
    return campaign


async def list_campaigns(session: AsyncSession, *, merchant_id: str) -> list[Campaign]:
    rows = await session.scalars(
        select(Campaign).where(Campaign.merchant_id == merchant_id).order_by(Campaign.created_at.desc())
    )
    return list(rows)


async def delete_campaign(session: AsyncSession, *, campaign_id: str) -> None:
    """Hard-deletes a campaign row. Only allowed from a terminal-but-inert
    status (draft/rejected/failed) -- an ACTIVE campaign has a live Shopify
    discount code and must be reversed first (reverse_campaign) so deleting
    the local record never orphans a still-redeemable discount."""
    campaign = await _load_campaign(session, campaign_id)
    if campaign.status not in CAMPAIGN_DELETABLE_STATUSES:
        raise InvalidStateTransitionError(
            f"campaign {campaign_id} cannot be deleted while {campaign.status.value} "
            "-- reverse it first if it is active",
            campaign_id=campaign_id,
            status=campaign.status.value,
        )
    await session.delete(campaign)
    await session.flush()


async def reverse_campaign(
    session: AsyncSession, shopify: ShopifyPort, ctx: RequestContext, *, campaign_id: str
) -> Campaign:
    """Deactivates a launched campaign's real Shopify discount code. Only
    operates on status == ACTIVE; on a Shopify failure the campaign stays
    ACTIVE and the error propagates -- never silently marked reversed when
    the discount is still live. Dashboard-only: there is deliberately no MCP
    tool for this, the same asymmetry as decide_campaign (a human undoes
    what an agent set in motion, not the agent itself)."""
    require_scope(ctx, Scope.CAMPAIGN_WRITE)
    campaign = await _load_campaign(session, campaign_id)
    if campaign.merchant_id != ctx.merchant_id:
        raise AuthorizationError(
            f"campaign {campaign_id} does not belong to merchant {ctx.merchant_id}", campaign_id=campaign_id
        )
    if campaign.status != CampaignStatus.ACTIVE:
        raise InvalidStateTransitionError(
            f"campaign {campaign_id} must be active to be reversed (current status: {campaign.status.value})",
            campaign_id=campaign_id,
        )
    if not campaign.shopify_discount_id:
        raise ValidationError(
            f"campaign {campaign_id} has no recorded Shopify discount id to deactivate",
            campaign_id=campaign_id,
        )

    await shopify.deactivate_discount_code(campaign.shopify_discount_id)

    _transition(campaign, CampaignStatus.REVERSED)
    campaign.reversed_at = datetime.now(UTC)
    await session.flush()
    return campaign


async def cleanup_synthetic_data(session: AsyncSession, shopify: ShopifyPort, ctx: RequestContext) -> dict:
    """Permanently removes every acs-synthetic-tagged order/customer this
    merchant's seed_synthetic_data calls have created. Same scope as
    creating the data (Scope.DATA_SEED_WRITE) -- whoever could seed it can
    also clean it up, and no one else."""
    require_scope(ctx, Scope.DATA_SEED_WRITE)
    return await shopify.delete_synthetic_data(tag=SYNTHETIC_DATA_TAG)


async def seed_synthetic_data(
    session: AsyncSession, shopify: ShopifyPort, ctx: RequestContext, *, order_count: int = 30
) -> dict:
    """Explicitly opt-in synthetic order/customer generation, tagged
    `SYNTHETIC_DATA_TAG` so an admin can find and remove them later. Requires
    Scope.DATA_SEED_WRITE -- deliberately a separate, narrower scope from
    Scope.CAMPAIGN_WRITE, since mutating a possibly-real store's data is a
    materially different risk from creating a discount code."""
    require_scope(ctx, Scope.DATA_SEED_WRITE)
    if order_count <= 0 or order_count > 200:
        raise ValidationError("order_count must be between 1 and 200", order_count=order_count)
    orders = await shopify.seed_synthetic_orders(count=order_count, tag=SYNTHETIC_DATA_TAG)
    return {"tag": SYNTHETIC_DATA_TAG, "orders_created": len(orders)}


async def record_metrics_snapshot(
    session: AsyncSession,
    *,
    merchant_id: str,
    period_start: datetime,
    period_end: datetime,
    revenue: Decimal,
    order_count: int,
    source: str,
    campaign_id: str | None = None,
) -> MetricsSnapshot:
    aov = (revenue / order_count) if order_count else Decimal("0")
    snapshot = MetricsSnapshot(
        merchant_id=merchant_id,
        campaign_id=campaign_id,
        period_start=period_start,
        period_end=period_end,
        revenue=revenue,
        order_count=order_count,
        aov=aov,
        source=source,
    )
    session.add(snapshot)
    await session.flush()
    return snapshot


async def list_metrics_snapshots(session: AsyncSession, *, merchant_id: str) -> list[MetricsSnapshot]:
    rows = await session.scalars(
        select(MetricsSnapshot)
        .where(MetricsSnapshot.merchant_id == merchant_id)
        .order_by(MetricsSnapshot.period_start.asc())
    )
    return list(rows)
