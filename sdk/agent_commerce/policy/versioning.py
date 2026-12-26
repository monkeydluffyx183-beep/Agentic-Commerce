"""Policy CRUD with versioning (prompt.md s41): changing any limit creates a new
Policy row with version = previous + 1 and deactivates the prior one. Existing
Approval rows keep the policy_version that was active when they were created
(policy/engine.py never mutates a Policy row in place), so an approval's
recorded reasoning stays valid even after the merchant/user tightens or loosens
their policy later. This is the only module that writes to db.models.Policy --
api/app/routes/policies.py must call create_initial_policy/create_new_version
rather than constructing a Policy row directly.
"""
from __future__ import annotations

from decimal import Decimal

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from agent_commerce.core.errors import ValidationError
from agent_commerce.db.models import Policy


def _validate_limits(
    *, max_transaction_amount: Decimal, daily_spend_limit: Decimal, approval_threshold: Decimal
) -> None:
    if max_transaction_amount <= 0 or daily_spend_limit <= 0 or approval_threshold <= 0:
        raise ValidationError("policy limits must be positive amounts")
    if approval_threshold > max_transaction_amount:
        raise ValidationError(
            "approval_threshold cannot exceed max_transaction_amount",
            approval_threshold=str(approval_threshold),
            max_transaction_amount=str(max_transaction_amount),
        )
    if max_transaction_amount > daily_spend_limit:
        raise ValidationError(
            "max_transaction_amount cannot exceed daily_spend_limit",
            max_transaction_amount=str(max_transaction_amount),
            daily_spend_limit=str(daily_spend_limit),
        )


async def create_initial_policy(
    session: AsyncSession,
    *,
    user_id: str,
    max_transaction_amount: Decimal,
    daily_spend_limit: Decimal,
    approval_threshold: Decimal,
    allowed_categories: list[str] | None = None,
    blocked_categories: list[str] | None = None,
    require_approval_for_new_merchant: bool = False,
) -> Policy:
    existing = await session.scalar(select(Policy.id).where(Policy.user_id == user_id).limit(1))
    if existing is not None:
        raise ValidationError(f"user {user_id} already has a policy; use create_new_version", user_id=user_id)

    _validate_limits(
        max_transaction_amount=max_transaction_amount,
        daily_spend_limit=daily_spend_limit,
        approval_threshold=approval_threshold,
    )
    policy = Policy(
        user_id=user_id,
        version=1,
        is_active=True,
        max_transaction_amount=max_transaction_amount,
        daily_spend_limit=daily_spend_limit,
        approval_threshold=approval_threshold,
        allowed_categories=allowed_categories or [],
        blocked_categories=blocked_categories or [],
        require_approval_for_new_merchant=require_approval_for_new_merchant,
    )
    session.add(policy)
    await session.flush()
    return policy


async def create_new_version(
    session: AsyncSession,
    *,
    user_id: str,
    max_transaction_amount: Decimal,
    daily_spend_limit: Decimal,
    approval_threshold: Decimal,
    allowed_categories: list[str] | None = None,
    blocked_categories: list[str] | None = None,
    require_approval_for_new_merchant: bool = False,
) -> Policy:
    from agent_commerce.policy.engine import get_active_policy

    current = await get_active_policy(session, user_id)
    _validate_limits(
        max_transaction_amount=max_transaction_amount,
        daily_spend_limit=daily_spend_limit,
        approval_threshold=approval_threshold,
    )

    current.is_active = False
    new_policy = Policy(
        user_id=user_id,
        version=current.version + 1,
        is_active=True,
        max_transaction_amount=max_transaction_amount,
        daily_spend_limit=daily_spend_limit,
        approval_threshold=approval_threshold,
        allowed_categories=allowed_categories if allowed_categories is not None else current.allowed_categories,
        blocked_categories=blocked_categories if blocked_categories is not None else current.blocked_categories,
        require_approval_for_new_merchant=require_approval_for_new_merchant,
    )
    session.add(new_policy)
    await session.flush()
    return new_policy


async def list_policy_history(session: AsyncSession, *, user_id: str) -> list[Policy]:
    rows = await session.scalars(
        select(Policy).where(Policy.user_id == user_id).order_by(Policy.version.desc())
    )
    return list(rows)
