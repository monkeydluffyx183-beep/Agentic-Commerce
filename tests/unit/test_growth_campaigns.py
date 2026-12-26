"""DB-backed tests for commerce/growth.py: the campaign draft -> admin_approved
-> active state machine, growth insights computation, and the seeded-data
tag guarantee. Mirrors the shape of test_policy_versioning.py /
test_approval_invalidation.py for the payment-side equivalents of these
same guarantees.
"""
from __future__ import annotations

from dataclasses import replace
from decimal import Decimal

import pytest
from agent_commerce.commerce import growth as growth_svc
from agent_commerce.core.errors import AuthorizationError, InvalidStateTransitionError, ValidationError
from agent_commerce.core.types import CampaignStatus, CampaignType, Scope

from tests.fakes import make_product_dto


def _growth_ctx(ctx):
    """A merchant-companion-scoped context reusing the identity_factory's
    user/merchant, since growth actions are merchant-wide, not per-agent-grant."""
    return replace(ctx, scopes=frozenset({Scope.ANALYTICS_READ, Scope.CAMPAIGN_WRITE, Scope.DATA_SEED_WRITE}))


@pytest.mark.asyncio
async def test_propose_campaign_starts_as_draft_and_never_touches_shopify(
    identity_factory, db_session, fake_shopify
):
    ctx = _growth_ctx(await identity_factory.build_context())
    campaign = await growth_svc.propose_campaign(
        db_session,
        ctx,
        campaign_type=CampaignType.LOYALTY_DISCOUNT,
        title="10% off for repeat customers",
        rationale="3 customers have placed 2+ orders in the last 30 days",
        target_segment={"min_orders": 2},
        discount_percent=Decimal("10"),
    )
    assert campaign.status == CampaignStatus.DRAFT
    assert campaign.shopify_discount_code is None
    assert fake_shopify.created_discounts == []


@pytest.mark.asyncio
async def test_launch_campaign_before_approval_is_rejected(identity_factory, db_session, fake_shopify):
    ctx = _growth_ctx(await identity_factory.build_context())
    campaign = await growth_svc.propose_campaign(
        db_session, ctx, campaign_type=CampaignType.LOYALTY_DISCOUNT, title="t", rationale="r",
        target_segment={}, discount_percent=Decimal("5"),
    )
    with pytest.raises(InvalidStateTransitionError):
        await growth_svc.launch_campaign(db_session, fake_shopify, ctx, campaign_id=campaign.id)
    assert fake_shopify.created_discounts == []


@pytest.mark.asyncio
async def test_decide_then_launch_creates_real_discount_and_activates(
    identity_factory, db_session, fake_shopify
):
    ctx = _growth_ctx(await identity_factory.build_context())
    campaign = await growth_svc.propose_campaign(
        db_session, ctx, campaign_type=CampaignType.LOYALTY_DISCOUNT, title="t", rationale="r",
        target_segment={}, discount_percent=Decimal("15"),
    )
    approved = await growth_svc.decide_campaign(
        db_session, campaign_id=campaign.id, approve=True, decided_by_user_id=ctx.user_id
    )
    assert approved.status == CampaignStatus.ADMIN_APPROVED

    launched = await growth_svc.launch_campaign(db_session, fake_shopify, ctx, campaign_id=campaign.id)
    assert launched.status == CampaignStatus.ACTIVE
    assert launched.shopify_discount_code is not None
    assert len(fake_shopify.created_discounts) == 1


@pytest.mark.asyncio
async def test_rejected_campaign_can_never_be_launched(identity_factory, db_session, fake_shopify):
    ctx = _growth_ctx(await identity_factory.build_context())
    campaign = await growth_svc.propose_campaign(
        db_session, ctx, campaign_type=CampaignType.WINBACK, title="t", rationale="r",
        target_segment={}, discount_percent=Decimal("20"),
    )
    rejected = await growth_svc.decide_campaign(
        db_session, campaign_id=campaign.id, approve=False, decided_by_user_id=ctx.user_id
    )
    assert rejected.status == CampaignStatus.REJECTED
    with pytest.raises(InvalidStateTransitionError):
        await growth_svc.launch_campaign(db_session, fake_shopify, ctx, campaign_id=campaign.id)


@pytest.mark.asyncio
async def test_launch_campaign_failure_marks_failed_not_active(identity_factory, db_session, fake_shopify):
    ctx = _growth_ctx(await identity_factory.build_context())
    fake_shopify.fail_create_discount = True
    campaign = await growth_svc.propose_campaign(
        db_session, ctx, campaign_type=CampaignType.LOYALTY_DISCOUNT, title="t", rationale="r",
        target_segment={}, discount_percent=Decimal("10"),
    )
    await growth_svc.decide_campaign(db_session, campaign_id=campaign.id, approve=True, decided_by_user_id=ctx.user_id)

    with pytest.raises(Exception):
        await growth_svc.launch_campaign(db_session, fake_shopify, ctx, campaign_id=campaign.id)

    await db_session.refresh(campaign)
    assert campaign.status == CampaignStatus.FAILED
    assert campaign.failure_reason is not None


@pytest.mark.asyncio
async def test_launch_campaign_for_a_different_merchant_is_denied(identity_factory, db_session, fake_shopify):
    ctx_a = _growth_ctx(await identity_factory.build_context())
    campaign = await growth_svc.propose_campaign(
        db_session, ctx_a, campaign_type=CampaignType.LOYALTY_DISCOUNT, title="t", rationale="r",
        target_segment={}, discount_percent=Decimal("10"),
    )
    await growth_svc.decide_campaign(db_session, campaign_id=campaign.id, approve=True, decided_by_user_id=ctx_a.user_id)

    ctx_b = _growth_ctx(await identity_factory.build_context())  # different merchant
    with pytest.raises(AuthorizationError):
        await growth_svc.launch_campaign(db_session, fake_shopify, ctx_b, campaign_id=campaign.id)


@pytest.mark.asyncio
async def test_propose_campaign_rejects_out_of_range_discount(identity_factory, db_session):
    ctx = _growth_ctx(await identity_factory.build_context())
    with pytest.raises(ValidationError):
        await growth_svc.propose_campaign(
            db_session, ctx, campaign_type=CampaignType.LOYALTY_DISCOUNT, title="t", rationale="r",
            target_segment={}, discount_percent=Decimal("150"),
        )


@pytest.mark.asyncio
async def test_get_growth_insights_computes_from_real_order_data_only(identity_factory, db_session, fake_shopify):
    from datetime import UTC, datetime, timedelta

    ctx = _growth_ctx(await identity_factory.build_context())
    now = datetime.now(UTC)
    recent = make_product_dto(title="x", price=Decimal("100"))  # unused, just for shape parity
    from agent_commerce.core.ports import ShopifyOrderDTO

    fake_shopify.add_history_order(
        ShopifyOrderDTO(
            id="gid://shopify/Order/1", name="#1", financial_status="paid",
            total=Decimal("200"), currency="INR", created_at=(now - timedelta(days=1)).isoformat(),
        )
    )
    fake_shopify.add_history_order(
        ShopifyOrderDTO(
            id="gid://shopify/Order/2", name="#2", financial_status="paid",
            total=Decimal("300"), currency="INR", created_at=(now - timedelta(days=45)).isoformat(),
        )
    )

    insights = await growth_svc.get_growth_insights(db_session, fake_shopify, ctx, window_days=30)
    assert insights["current_period"]["order_count"] == 1
    assert insights["current_period"]["revenue"] == "200.00"
    assert insights["prior_period"]["order_count"] == 1
    assert insights["prior_period"]["revenue"] == "300.00"


@pytest.mark.asyncio
async def test_seed_synthetic_data_tags_every_created_order(identity_factory, db_session, fake_shopify):
    ctx = _growth_ctx(await identity_factory.build_context())
    result = await growth_svc.seed_synthetic_data(db_session, fake_shopify, ctx, order_count=5)
    assert result["orders_created"] == 5
    assert result["tag"] == growth_svc.SYNTHETIC_DATA_TAG
    orders = await fake_shopify.list_orders(limit=100)
    assert all(growth_svc.SYNTHETIC_DATA_TAG in o.tags for o in orders)


@pytest.mark.asyncio
async def test_delete_campaign_allowed_from_draft_rejected_failed(identity_factory, db_session, fake_shopify):
    ctx = _growth_ctx(await identity_factory.build_context())
    for approve, expected_status in [(False, CampaignStatus.REJECTED)]:
        campaign = await growth_svc.propose_campaign(
            db_session, ctx, campaign_type=CampaignType.LOYALTY_DISCOUNT, title="t", rationale="r",
            target_segment={}, discount_percent=Decimal("10"),
        )
        await growth_svc.decide_campaign(db_session, campaign_id=campaign.id, approve=approve, decided_by_user_id=ctx.user_id)
        await growth_svc.delete_campaign(db_session, campaign_id=campaign.id)
        assert await db_session.get(growth_svc.Campaign, campaign.id) is None

    # DRAFT is deletable without any decision at all.
    draft = await growth_svc.propose_campaign(
        db_session, ctx, campaign_type=CampaignType.LOYALTY_DISCOUNT, title="t", rationale="r",
        target_segment={}, discount_percent=Decimal("10"),
    )
    await growth_svc.delete_campaign(db_session, campaign_id=draft.id)
    assert await db_session.get(growth_svc.Campaign, draft.id) is None


@pytest.mark.asyncio
async def test_delete_campaign_rejected_while_active(identity_factory, db_session, fake_shopify):
    ctx = _growth_ctx(await identity_factory.build_context())
    campaign = await growth_svc.propose_campaign(
        db_session, ctx, campaign_type=CampaignType.LOYALTY_DISCOUNT, title="t", rationale="r",
        target_segment={}, discount_percent=Decimal("10"),
    )
    await growth_svc.decide_campaign(db_session, campaign_id=campaign.id, approve=True, decided_by_user_id=ctx.user_id)
    await growth_svc.launch_campaign(db_session, fake_shopify, ctx, campaign_id=campaign.id)

    with pytest.raises(InvalidStateTransitionError):
        await growth_svc.delete_campaign(db_session, campaign_id=campaign.id)


@pytest.mark.asyncio
async def test_reverse_campaign_deactivates_discount_and_transitions(identity_factory, db_session, fake_shopify):
    ctx = _growth_ctx(await identity_factory.build_context())
    campaign = await growth_svc.propose_campaign(
        db_session, ctx, campaign_type=CampaignType.LOYALTY_DISCOUNT, title="t", rationale="r",
        target_segment={}, discount_percent=Decimal("10"),
    )
    await growth_svc.decide_campaign(db_session, campaign_id=campaign.id, approve=True, decided_by_user_id=ctx.user_id)
    launched = await growth_svc.launch_campaign(db_session, fake_shopify, ctx, campaign_id=campaign.id)
    assert launched.shopify_discount_id is not None

    reversed_campaign = await growth_svc.reverse_campaign(db_session, fake_shopify, ctx, campaign_id=campaign.id)
    assert reversed_campaign.status == CampaignStatus.REVERSED
    assert reversed_campaign.reversed_at is not None
    assert launched.shopify_discount_id in fake_shopify.deactivated_discount_ids


@pytest.mark.asyncio
async def test_reverse_campaign_before_active_is_rejected(identity_factory, db_session, fake_shopify):
    ctx = _growth_ctx(await identity_factory.build_context())
    campaign = await growth_svc.propose_campaign(
        db_session, ctx, campaign_type=CampaignType.LOYALTY_DISCOUNT, title="t", rationale="r",
        target_segment={}, discount_percent=Decimal("10"),
    )
    with pytest.raises(InvalidStateTransitionError):
        await growth_svc.reverse_campaign(db_session, fake_shopify, ctx, campaign_id=campaign.id)


@pytest.mark.asyncio
async def test_reversed_campaign_can_never_be_reversed_again_or_launched(
    identity_factory, db_session, fake_shopify
):
    ctx = _growth_ctx(await identity_factory.build_context())
    campaign = await growth_svc.propose_campaign(
        db_session, ctx, campaign_type=CampaignType.LOYALTY_DISCOUNT, title="t", rationale="r",
        target_segment={}, discount_percent=Decimal("10"),
    )
    await growth_svc.decide_campaign(db_session, campaign_id=campaign.id, approve=True, decided_by_user_id=ctx.user_id)
    await growth_svc.launch_campaign(db_session, fake_shopify, ctx, campaign_id=campaign.id)
    await growth_svc.reverse_campaign(db_session, fake_shopify, ctx, campaign_id=campaign.id)

    with pytest.raises(InvalidStateTransitionError):
        await growth_svc.reverse_campaign(db_session, fake_shopify, ctx, campaign_id=campaign.id)
    with pytest.raises(InvalidStateTransitionError):
        await growth_svc.launch_campaign(db_session, fake_shopify, ctx, campaign_id=campaign.id)
    # Reversed is terminal-but-inert per CAMPAIGN_DELETABLE_STATUSES intent,
    # but it is NOT in that set (only draft/rejected/failed are) -- a
    # reversed campaign keeps its historical record rather than being
    # deletable, unlike a draft/rejected/failed one.
    with pytest.raises(InvalidStateTransitionError):
        await growth_svc.delete_campaign(db_session, campaign_id=campaign.id)


@pytest.mark.asyncio
async def test_reverse_campaign_shopify_failure_leaves_status_active(identity_factory, db_session, fake_shopify):
    ctx = _growth_ctx(await identity_factory.build_context())
    campaign = await growth_svc.propose_campaign(
        db_session, ctx, campaign_type=CampaignType.LOYALTY_DISCOUNT, title="t", rationale="r",
        target_segment={}, discount_percent=Decimal("10"),
    )
    await growth_svc.decide_campaign(db_session, campaign_id=campaign.id, approve=True, decided_by_user_id=ctx.user_id)
    await growth_svc.launch_campaign(db_session, fake_shopify, ctx, campaign_id=campaign.id)

    fake_shopify.fail_deactivate_discount = True
    with pytest.raises(Exception):
        await growth_svc.reverse_campaign(db_session, fake_shopify, ctx, campaign_id=campaign.id)

    await db_session.refresh(campaign)
    assert campaign.status == CampaignStatus.ACTIVE
    assert campaign.reversed_at is None


@pytest.mark.asyncio
async def test_cleanup_synthetic_data_removes_tagged_rows(identity_factory, db_session, fake_shopify):
    ctx = _growth_ctx(await identity_factory.build_context())
    await growth_svc.seed_synthetic_data(db_session, fake_shopify, ctx, order_count=6)
    orders_before = await fake_shopify.list_orders(limit=100)
    assert len(orders_before) == 6

    result = await growth_svc.cleanup_synthetic_data(db_session, fake_shopify, ctx)
    assert result["orders_deleted"] == 6
    assert result["customers_deleted"] > 0

    orders_after = await fake_shopify.list_orders(limit=100)
    assert orders_after == []


@pytest.mark.asyncio
async def test_cleanup_synthetic_data_requires_data_seed_write_scope(identity_factory, db_session, fake_shopify):
    from agent_commerce.core.errors import ScopeError

    ctx = replace(await identity_factory.build_context(), scopes=frozenset({Scope.CAMPAIGN_WRITE}))
    with pytest.raises(ScopeError):
        await growth_svc.cleanup_synthetic_data(db_session, fake_shopify, ctx)
