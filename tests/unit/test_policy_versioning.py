"""DB-backed tests for policy/versioning.py (prompt.md s41): changing a policy
creates a new version and deactivates the old one, while an existing Approval
keeps pointing at the policy_version that was active when it was created.
"""
from __future__ import annotations

from decimal import Decimal

import pytest
from agent_commerce.commerce import cart as cart_svc
from agent_commerce.commerce import catalog as catalog_svc
from agent_commerce.commerce import checkout as checkout_svc
from agent_commerce.config import get_config
from agent_commerce.core.types import PolicyDecision
from agent_commerce.db.models import Policy
from agent_commerce.policy.versioning import create_initial_policy, create_new_version, list_policy_history
from sqlalchemy import select

from tests.fakes import make_product_dto


@pytest.mark.asyncio
async def test_create_new_version_bumps_version_and_deactivates_old(db_session):
    from agent_commerce.db.models import User

    user = User(email="versioning-test@example.com", display_name="Versioning Test")
    db_session.add(user)
    await db_session.flush()

    v1 = await create_initial_policy(
        db_session,
        user_id=user.id,
        max_transaction_amount=Decimal("5000"),
        daily_spend_limit=Decimal("15000"),
        approval_threshold=Decimal("2000"),
        allowed_categories=["electronics", "clothing", "books"],
    )
    assert v1.version == 1
    assert v1.is_active is True

    v2 = await create_new_version(
        db_session,
        user_id=user.id,
        max_transaction_amount=Decimal("8000"),
        daily_spend_limit=Decimal("20000"),
        approval_threshold=Decimal("3000"),
    )
    assert v2.version == 2
    assert v2.is_active is True

    # Old row is now deactivated in the DB, not just in memory.
    reloaded_v1 = await db_session.get(Policy, v1.id)
    assert reloaded_v1.is_active is False

    v3 = await create_new_version(
        db_session,
        user_id=user.id,
        max_transaction_amount=Decimal("9000"),
        daily_spend_limit=Decimal("25000"),
        approval_threshold=Decimal("3500"),
    )
    assert v3.version == 3

    history = await list_policy_history(db_session, user_id=user.id)
    assert [p.version for p in history] == [3, 2, 1]
    assert [p.is_active for p in history] == [True, False, False]


@pytest.mark.asyncio
async def test_create_initial_policy_twice_rejected(db_session):
    from agent_commerce.core.errors import ValidationError
    from agent_commerce.db.models import User

    user = User(email="versioning-test2@example.com", display_name="Versioning Test 2")
    db_session.add(user)
    await db_session.flush()

    await create_initial_policy(
        db_session,
        user_id=user.id,
        max_transaction_amount=Decimal("5000"),
        daily_spend_limit=Decimal("15000"),
        approval_threshold=Decimal("2000"),
    )
    with pytest.raises(ValidationError):
        await create_initial_policy(
            db_session,
            user_id=user.id,
            max_transaction_amount=Decimal("5000"),
            daily_spend_limit=Decimal("15000"),
            approval_threshold=Decimal("2000"),
        )


@pytest.mark.asyncio
async def test_approval_retains_policy_version_after_new_version_created(
    identity_factory, db_session, fake_shopify
):
    """The core prompt.md s41 guarantee: an Approval created under policy v1
    still reports policy_version=1 after the user changes their policy to v2 --
    policy/engine.py never mutates a Policy row in place, and Approval.policy_version
    is copied at creation time, not looked up live."""
    ctx = await identity_factory.build_context(
        policy_kwargs={"approval_threshold": Decimal("100")}  # force REQUIRES_APPROVAL
    )

    dto = make_product_dto(title="Denim Jacket", price=Decimal("999"), category="clothing")
    fake_shopify.add_product(dto)
    product = await catalog_svc.upsert_product_projection(db_session, merchant_id=ctx.merchant_id, dto=dto)
    variant = product.variants[0]

    cart = await cart_svc.create_cart(db_session, ctx, lines=[{"variant_id": variant.id, "quantity": 1}])
    checkout = await checkout_svc.create_checkout(db_session, fake_shopify, get_config(), ctx, cart_id=cart.id)
    policy_result = await checkout_svc.evaluate_and_maybe_require_approval(db_session, ctx, checkout=checkout)
    assert policy_result.decision == PolicyDecision.REQUIRES_APPROVAL
    assert policy_result.policy_version == 1

    approval = await checkout_svc.create_approval_request(db_session, ctx, checkout=checkout, policy_result=policy_result)
    assert approval.policy_version == 1

    # User tightens/changes their policy -- creates policy version 2.
    new_policy = await create_new_version(
        db_session,
        user_id=ctx.user_id,
        max_transaction_amount=Decimal("9000"),
        daily_spend_limit=Decimal("20000"),
        approval_threshold=Decimal("500"),
    )
    assert new_policy.version == 2

    # The already-created Approval must still report the OLD version.
    await db_session.refresh(approval)
    assert approval.policy_version == 1

    active_policy = await db_session.scalar(
        select(Policy).where(Policy.user_id == ctx.user_id, Policy.is_active.is_(True))
    )
    assert active_policy.version == 2
