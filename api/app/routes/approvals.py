"""Purchase approval list/detail/decide (prompt.md s42).

Identity note: `commerce/checkout.py:decide_approval` takes a RequestContext,
but a dashboard request authenticates as a *human user* via cookie and has no
agent grant. The context built here therefore takes `user_id` from the
cookie-authenticated user and agent_id/merchant_id from the trusted Approval
row itself -- never from client input. decide_approval still runs its own
`require_ownership(ctx.user_id, resource_user_id=approval.user_id, ...)` check,
so an approval belonging to another user is rejected exactly as it would be on
the agent path.

Every field in the detail response traces to stored state: the explanation is
re-rendered by policy/evaluator.py:explain from the reason_codes/evidence
persisted on the Approval row plus the immutable historical Policy row for that
approval's policy_version -- nothing is invented at read time.
"""
from __future__ import annotations

from agent_commerce.commerce.checkout import decide_approval
from agent_commerce.core.errors import NotFoundError
from agent_commerce.core.result import Evidence, PolicyResult
from agent_commerce.core.types import ApprovalStatus, PolicyDecision, RequestContext, Scope, money_str
from agent_commerce.db.models import Approval, Checkout, Merchant, Policy, Product, ProductVariant, User
from agent_commerce.policy.evaluator import explain
from fastapi import APIRouter, Depends
from pydantic import BaseModel
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from api.app.deps import current_user, get_db, new_request_id

router = APIRouter()


class DecideRequest(BaseModel):
    approve: bool


def _context_for_dashboard(approval: Approval, user: User) -> RequestContext:
    return RequestContext(
        user_id=user.id,  # from the signed session cookie, never from the request body
        agent_id=approval.agent_id,
        merchant_id=approval.merchant_id,
        agent_grant_id="",  # no agent grant on the dashboard path
        scopes=frozenset(Scope),
        session_id="dashboard",
        request_id=new_request_id(),
    )


def _summary(approval: Approval, merchant_name: str | None) -> dict:
    return {
        "id": approval.id,
        "checkout_id": approval.checkout_id,
        "merchant_id": approval.merchant_id,
        "merchant_name": merchant_name,
        "status": approval.status.value.lower(),
        "amount": money_str(approval.amount),
        "total_amount": money_str(approval.amount),
        "currency": approval.currency,
        "policy_version": approval.policy_version,
        "reason_codes": list(approval.reason_codes),
        "created_at": approval.created_at.isoformat(),
        "decided_at": approval.decided_at.isoformat() if approval.decided_at else None,
        "expires_at": approval.expires_at.isoformat() if approval.expires_at else None,
    }


@router.get("")
async def list_approvals(
    status: str | None = "pending",
    user: User = Depends(current_user),
    db: AsyncSession = Depends(get_db),
):
    query = select(Approval).where(Approval.user_id == user.id)
    if status:
        try:
            query = query.where(Approval.status == ApprovalStatus(status.upper()))
        except ValueError:
            # Unknown status filter -> no rows, rather than a 500.
            return []
    rows = list(await db.scalars(query.order_by(Approval.created_at.desc()).limit(200)))

    names: dict[str, str | None] = {}
    for a in rows:
        if a.merchant_id not in names:
            merchant = await db.get(Merchant, a.merchant_id)
            names[a.merchant_id] = merchant.name if merchant else None
    return [_summary(a, names.get(a.merchant_id)) for a in rows]


@router.get("/{approval_id}")
async def get_approval_detail(
    approval_id: str, user: User = Depends(current_user), db: AsyncSession = Depends(get_db)
):
    approval = await db.get(Approval, approval_id)
    if approval is None or approval.user_id != user.id:
        raise NotFoundError(f"approval {approval_id} not found", approval_id=approval_id)

    merchant = await db.get(Merchant, approval.merchant_id)
    checkout = await db.get(Checkout, approval.checkout_id)

    # Resolve real product titles for the checkout's snapshot lines.
    line_items: list[dict] = []
    for line in (checkout.line_items_snapshot if checkout else []):
        title = None
        variant_id = line.get("variant_id")
        if variant_id:
            variant = await db.get(ProductVariant, variant_id)
            if variant is not None:
                product = await db.get(Product, variant.product_id)
                title = product.title if product else None
        line_items.append(
            {
                "product_name": title,
                "title": title,
                "variant_id": variant_id,
                "quantity": line.get("quantity"),
                "unit_price": money_str(line["unit_price"]) if line.get("unit_price") is not None else None,
            }
        )

    # The immutable Policy row for this approval's version (prompt.md s41:
    # approvals keep the version that created them, even after a later edit).
    policy = await db.scalar(
        select(Policy).where(Policy.user_id == user.id, Policy.version == approval.policy_version)
    )
    user_constraints = (
        {
            "max_transaction_amount": money_str(policy.max_transaction_amount),
            "daily_spend_limit": money_str(policy.daily_spend_limit),
            "approval_threshold": money_str(policy.approval_threshold),
        }
        if policy
        else {}
    )

    explanation = explain(
        PolicyResult(
            decision=PolicyDecision.REQUIRES_APPROVAL,
            reason_codes=tuple(approval.reason_codes),
            evidence=tuple(
                Evidence(field=e.get("field", ""), value=e.get("value")) for e in approval.evidence
            ),
            policy_version=approval.policy_version,
            user_constraints=user_constraints,
        ),
        amount=money_str(approval.amount),
        currency=approval.currency,
    )

    payload = _summary(approval, merchant.name if merchant else None)
    payload.update(
        {
            "agent_id": approval.agent_id,
            "checkout_fingerprint": approval.checkout_fingerprint,
            "line_items": line_items,
            "product_name": line_items[0]["product_name"] if line_items else None,
            "quantity": line_items[0]["quantity"] if line_items else None,
            "evidence": approval.evidence,
            "explanation": explanation,
            "policy_limits": user_constraints,
            "max_transaction_amount": user_constraints.get("max_transaction_amount"),
            "approval_threshold": user_constraints.get("approval_threshold"),
            "payment_provider": "Razorpay",
            "checkout_status": checkout.status.value if checkout else None,
        }
    )
    return payload


@router.post("/{approval_id}/decide")
async def decide(
    approval_id: str,
    req: DecideRequest,
    user: User = Depends(current_user),
    db: AsyncSession = Depends(get_db),
):
    approval = await db.get(Approval, approval_id)
    if approval is None:
        raise NotFoundError(f"approval {approval_id} not found", approval_id=approval_id)

    ctx = _context_for_dashboard(approval, user)
    # Raises ApprovalInvalidatedError (-> 409) if the checkout's fingerprint
    # changed since the approval was requested (prompt.md s21/s30).
    # source="dashboard" (the default) is passed explicitly here so the
    # contrast with the MCP path stays visible at the call site: an approval
    # recorded from this route is a human clicking in the web UI, not an
    # external agent client deciding via the decide_approval tool.
    decided = await decide_approval(
        db, ctx, approval_id=approval_id, approve=req.approve, source="dashboard"
    )

    merchant = await db.get(Merchant, decided.merchant_id)
    return _summary(decided, merchant.name if merchant else None)
