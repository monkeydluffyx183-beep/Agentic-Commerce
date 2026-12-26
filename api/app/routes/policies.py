"""Versioned spending policy (prompt.md s41).

POST creates version 1; PUT creates version N+1 and deactivates the prior one.
Existing Approval rows keep the policy_version active when they were created --
policy/versioning.py never mutates a Policy row in place.
"""
from __future__ import annotations

from decimal import Decimal

from agent_commerce.db.models import Policy, User
from agent_commerce.policy.engine import get_active_policy
from agent_commerce.policy.versioning import create_initial_policy, create_new_version, list_policy_history
from fastapi import APIRouter, Depends
from pydantic import BaseModel, Field
from sqlalchemy.ext.asyncio import AsyncSession

from api.app.deps import current_admin, current_user, get_db

router = APIRouter()


class PolicyRequest(BaseModel):
    max_transaction_amount: Decimal = Field(gt=0)
    daily_spend_limit: Decimal = Field(gt=0)
    approval_threshold: Decimal = Field(gt=0)
    allowed_categories: list[str] = Field(default_factory=list)
    blocked_categories: list[str] = Field(default_factory=list)
    require_approval_for_new_merchant: bool = False


def _policy_payload(p: Policy) -> dict:
    return {
        "id": p.id,
        "version": p.version,
        "policy_version": p.version,
        "is_active": p.is_active,
        "max_transaction_amount": str(p.max_transaction_amount),
        "daily_spend_limit": str(p.daily_spend_limit),
        "approval_threshold": str(p.approval_threshold),
        "allowed_categories": p.allowed_categories,
        "blocked_categories": p.blocked_categories,
        "require_approval_for_new_merchant": p.require_approval_for_new_merchant,
        "created_at": p.created_at.isoformat(),
    }


@router.get("/active")
async def get_active(user: User = Depends(current_user), db: AsyncSession = Depends(get_db)):
    # Raises NotFoundError -> 404 when no policy exists yet; the dashboard
    # treats that as "not configured" rather than an error.
    return _policy_payload(await get_active_policy(db, user.id))


@router.get("/history")
async def get_history(user: User = Depends(current_user), db: AsyncSession = Depends(get_db)):
    rows = await list_policy_history(db, user_id=user.id)
    return [_policy_payload(p) for p in rows]


@router.post("")
async def create_policy(
    req: PolicyRequest, user: User = Depends(current_admin), db: AsyncSession = Depends(get_db)
):
    policy = await create_initial_policy(
        db,
        user_id=user.id,
        max_transaction_amount=req.max_transaction_amount,
        daily_spend_limit=req.daily_spend_limit,
        approval_threshold=req.approval_threshold,
        allowed_categories=req.allowed_categories,
        blocked_categories=req.blocked_categories,
        require_approval_for_new_merchant=req.require_approval_for_new_merchant,
    )
    return _policy_payload(policy)


@router.put("")
async def update_policy(
    req: PolicyRequest, user: User = Depends(current_admin), db: AsyncSession = Depends(get_db)
):
    policy = await create_new_version(
        db,
        user_id=user.id,
        max_transaction_amount=req.max_transaction_amount,
        daily_spend_limit=req.daily_spend_limit,
        approval_threshold=req.approval_threshold,
        allowed_categories=req.allowed_categories,
        blocked_categories=req.blocked_categories,
        require_approval_for_new_merchant=req.require_approval_for_new_merchant,
    )
    return _policy_payload(policy)
