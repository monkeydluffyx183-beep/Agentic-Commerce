"""Growth insights, campaigns, metrics snapshots, and synthetic-data seeding
for the merchant-companion agent (an admin-facing persona -- see
docs/ARCHITECTURE.md "Merchant companion" and commerce/growth.py).

Identity note, same pattern as api/app/routes/approvals.py: an admin's
dashboard request authenticates via the `acs_session` cookie (a human, no
agent grant), but commerce/growth.py's functions take a RequestContext.
`_growth_ctx` below builds one scoped to exactly the three growth scopes,
using the admin's own user_id/merchant_id -- never anything from the request
body. `launch_campaign` still re-checks Scope.CAMPAIGN_WRITE and campaign
ownership itself, so this is defense in depth, not the only gate.

Every route here is admin-only: growth/revenue data and campaign actions are
store-operator concerns, not something a customer account should read or
trigger.
"""
from __future__ import annotations

from datetime import UTC, datetime, timedelta
from decimal import Decimal

from agent_commerce.commerce import growth as growth_svc
from agent_commerce.config import AppConfig
from agent_commerce.core.errors import NotFoundError, ValidationError
from agent_commerce.core.ports import ShopifyPort
from agent_commerce.core.types import RequestContext, Scope, money_str
from agent_commerce.db.models import Campaign, Merchant, MetricsSnapshot, User
from fastapi import APIRouter, Depends
from pydantic import BaseModel, Field
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from api.app.deps import current_admin, get_app_config, get_db, get_shopify_port, new_request_id

router = APIRouter()

_GROWTH_SCOPES = frozenset({Scope.ANALYTICS_READ, Scope.CAMPAIGN_WRITE, Scope.DATA_SEED_WRITE})


class DecideCampaignRequest(BaseModel):
    approve: bool


class SeedDataRequest(BaseModel):
    order_count: int = Field(default=30, ge=1, le=200)
    # Explicit typed confirmation the dashboard requires before this call is
    # even made -- enforced client-side, but also required server-side so a
    # scripted call can't skip the safety check the UI shows.
    confirm: bool = False


async def _admin_merchant(db: AsyncSession, user: User) -> Merchant:
    merchant = await db.scalar(
        select(Merchant).where(Merchant.owner_user_id == user.id).order_by(Merchant.created_at.desc())
    )
    if merchant is None:
        raise ValidationError("create a merchant before using growth features")
    return merchant


def _growth_ctx(*, user: User, merchant_id: str) -> RequestContext:
    return RequestContext(
        user_id=user.id,
        agent_id="",  # no agent grant on this dashboard path -- see module docstring
        merchant_id=merchant_id,
        agent_grant_id="",
        scopes=_GROWTH_SCOPES,
        session_id="dashboard-growth",
        request_id=new_request_id(),
    )


def _campaign_payload(c: Campaign) -> dict:
    return {
        "id": c.id,
        "type": c.type.value,
        "status": c.status.value,
        "title": c.title,
        "rationale": c.rationale,
        "target_segment": c.target_segment,
        "discount_percent": str(c.discount_percent) if c.discount_percent is not None else None,
        "shopify_discount_code": c.shopify_discount_code,
        "failure_reason": c.failure_reason,
        "created_at": c.created_at.isoformat(),
        "decided_at": c.decided_at.isoformat() if c.decided_at else None,
        "launched_at": c.launched_at.isoformat() if c.launched_at else None,
        "reversed_at": c.reversed_at.isoformat() if c.reversed_at else None,
    }


def _snapshot_payload(s: MetricsSnapshot) -> dict:
    return {
        "id": s.id,
        "campaign_id": s.campaign_id,
        "period_start": s.period_start.isoformat(),
        "period_end": s.period_end.isoformat(),
        "revenue": money_str(s.revenue),
        "order_count": s.order_count,
        "aov": money_str(s.aov),
        "source": s.source,
    }


@router.get("/insights")
async def get_insights(
    window_days: int = 30,
    user: User = Depends(current_admin),
    db: AsyncSession = Depends(get_db),
    shopify: ShopifyPort = Depends(get_shopify_port),
):
    merchant = await _admin_merchant(db, user)
    ctx = _growth_ctx(user=user, merchant_id=merchant.id)
    return await growth_svc.get_growth_insights(db, shopify, ctx, window_days=window_days)


@router.get("/customer-segments")
async def get_customer_segments(
    user: User = Depends(current_admin),
    db: AsyncSession = Depends(get_db),
    shopify: ShopifyPort = Depends(get_shopify_port),
):
    merchant = await _admin_merchant(db, user)
    ctx = _growth_ctx(user=user, merchant_id=merchant.id)
    return await growth_svc.get_customer_segments(db, shopify, ctx)


@router.get("/campaigns")
async def list_campaigns(user: User = Depends(current_admin), db: AsyncSession = Depends(get_db)):
    merchant = await _admin_merchant(db, user)
    rows = await growth_svc.list_campaigns(db, merchant_id=merchant.id)
    return [_campaign_payload(c) for c in rows]


@router.get("/campaigns/{campaign_id}")
async def get_campaign(
    campaign_id: str, user: User = Depends(current_admin), db: AsyncSession = Depends(get_db)
):
    merchant = await _admin_merchant(db, user)
    campaign = await db.get(Campaign, campaign_id)
    if campaign is None or campaign.merchant_id != merchant.id:
        raise NotFoundError(f"campaign {campaign_id} not found", campaign_id=campaign_id)
    return _campaign_payload(campaign)


@router.post("/campaigns/{campaign_id}/decide")
async def decide_campaign(
    campaign_id: str,
    req: DecideCampaignRequest,
    user: User = Depends(current_admin),
    db: AsyncSession = Depends(get_db),
):
    merchant = await _admin_merchant(db, user)
    campaign = await db.get(Campaign, campaign_id)
    if campaign is None or campaign.merchant_id != merchant.id:
        raise NotFoundError(f"campaign {campaign_id} not found", campaign_id=campaign_id)
    decided = await growth_svc.decide_campaign(
        db, campaign_id=campaign_id, approve=req.approve, decided_by_user_id=user.id
    )
    return _campaign_payload(decided)


@router.post("/campaigns/{campaign_id}/launch")
async def launch_campaign(
    campaign_id: str,
    user: User = Depends(current_admin),
    db: AsyncSession = Depends(get_db),
    shopify: ShopifyPort = Depends(get_shopify_port),
):
    merchant = await _admin_merchant(db, user)
    campaign = await db.get(Campaign, campaign_id)
    if campaign is None or campaign.merchant_id != merchant.id:
        raise NotFoundError(f"campaign {campaign_id} not found", campaign_id=campaign_id)
    ctx = _growth_ctx(user=user, merchant_id=merchant.id)
    launched = await growth_svc.launch_campaign(db, shopify, ctx, campaign_id=campaign_id)
    return _campaign_payload(launched)


@router.post("/campaigns/{campaign_id}/reverse")
async def reverse_campaign(
    campaign_id: str,
    user: User = Depends(current_admin),
    db: AsyncSession = Depends(get_db),
    shopify: ShopifyPort = Depends(get_shopify_port),
):
    """Deactivates a launched campaign's real Shopify discount code. Only
    valid on an active campaign -- see commerce/growth.py:reverse_campaign."""
    merchant = await _admin_merchant(db, user)
    campaign = await db.get(Campaign, campaign_id)
    if campaign is None or campaign.merchant_id != merchant.id:
        raise NotFoundError(f"campaign {campaign_id} not found", campaign_id=campaign_id)
    ctx = _growth_ctx(user=user, merchant_id=merchant.id)
    reversed_campaign = await growth_svc.reverse_campaign(db, shopify, ctx, campaign_id=campaign_id)
    return _campaign_payload(reversed_campaign)


@router.delete("/campaigns/{campaign_id}")
async def delete_campaign(
    campaign_id: str, user: User = Depends(current_admin), db: AsyncSession = Depends(get_db)
):
    """Hard-deletes a campaign. Only draft/rejected/failed campaigns can be
    removed this way -- an active one must be reversed first (see
    commerce/growth.py:delete_campaign's CAMPAIGN_DELETABLE_STATUSES guard)."""
    merchant = await _admin_merchant(db, user)
    campaign = await db.get(Campaign, campaign_id)
    if campaign is None or campaign.merchant_id != merchant.id:
        raise NotFoundError(f"campaign {campaign_id} not found", campaign_id=campaign_id)
    await growth_svc.delete_campaign(db, campaign_id=campaign_id)
    return {"deleted": True, "campaign_id": campaign_id}


@router.get("/metrics-snapshot")
async def metrics_snapshot(
    window_days: int = 30,
    user: User = Depends(current_admin),
    db: AsyncSession = Depends(get_db),
    shopify: ShopifyPort = Depends(get_shopify_port),
    config: AppConfig = Depends(get_app_config),
):
    """Records a fresh snapshot for `window_days` (source="baseline" unless an
    active campaign already covers this window) and returns the full stored
    history so the dashboard can chart before/after around a campaign."""
    merchant = await _admin_merchant(db, user)
    ctx = _growth_ctx(user=user, merchant_id=merchant.id)
    insights = await growth_svc.get_growth_insights(db, shopify, ctx, window_days=window_days)

    active_campaign = await db.scalar(
        select(Campaign)
        .where(Campaign.merchant_id == merchant.id, Campaign.status == "active")
        .order_by(Campaign.launched_at.desc())
    )
    now = datetime.now(UTC)
    current = insights["current_period"]
    await growth_svc.record_metrics_snapshot(
        db,
        merchant_id=merchant.id,
        period_start=now - timedelta(days=window_days),
        period_end=now,
        revenue=Decimal(current["revenue"]),
        order_count=current["order_count"],
        source="post_campaign" if active_campaign else "baseline",
        campaign_id=active_campaign.id if active_campaign else None,
    )

    history = await growth_svc.list_metrics_snapshots(db, merchant_id=merchant.id)
    return {"insights": insights, "history": [_snapshot_payload(s) for s in history]}


@router.post("/seed-data")
async def seed_data(
    req: SeedDataRequest,
    user: User = Depends(current_admin),
    db: AsyncSession = Depends(get_db),
    shopify: ShopifyPort = Depends(get_shopify_port),
):
    if not req.confirm:
        raise ValidationError(
            "seeding synthetic data requires explicit confirmation (confirm=true)"
        )
    merchant = await _admin_merchant(db, user)
    ctx = _growth_ctx(user=user, merchant_id=merchant.id)
    return await growth_svc.seed_synthetic_data(db, shopify, ctx, order_count=req.order_count)


@router.post("/seed-data/cleanup")
async def cleanup_seed_data(
    user: User = Depends(current_admin),
    db: AsyncSession = Depends(get_db),
    shopify: ShopifyPort = Depends(get_shopify_port),
):
    """Permanently removes every acs-synthetic-tagged order/customer this
    merchant's seed-data calls have created. Not exposed in the dashboard UI
    (same reasoning as seed-data itself -- a testing/demo aid, not a casual
    control); call directly or via an MCP-capable client with
    Scope.DATA_SEED_WRITE."""
    merchant = await _admin_merchant(db, user)
    ctx = _growth_ctx(user=user, merchant_id=merchant.id)
    return await growth_svc.cleanup_synthetic_data(db, shopify, ctx)
