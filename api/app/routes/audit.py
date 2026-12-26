"""Raw audit ledger reads (prompt.md s31).

Scoped to the authenticated user, or to a merchant the user owns. There is no
unscoped "all events" read -- one user can never page through another's ledger.
"""
from __future__ import annotations

from agent_commerce.audit.ledger import list_for_merchant, list_for_transaction, list_for_user
from agent_commerce.core.errors import NotFoundError
from agent_commerce.db.models import AuditEvent, Merchant, User
from agent_commerce.identity.grants import require_ownership
from fastapi import APIRouter, Depends, Query
from sqlalchemy.ext.asyncio import AsyncSession

from api.app.deps import current_user, get_db

router = APIRouter()


def _event_payload(e: AuditEvent) -> dict:
    return {
        "id": e.id,
        "timestamp": e.timestamp.isoformat(),
        "request_id": e.request_id,
        "session_id": e.session_id,
        "user_id": e.user_id,
        "agent_id": e.agent_id,
        "merchant_id": e.merchant_id,
        "source": e.source,
        "action": e.action,
        "resource_type": e.resource_type,
        "resource_id": e.resource_id,
        "input_hash": e.input_hash,
        "policy_version": e.policy_version,
        "policy_decision": e.policy_decision,
        "approval_id": e.approval_id,
        "shopify_resource_id": e.shopify_resource_id,
        "razorpay_order_id": e.razorpay_order_id,
        "razorpay_payment_id": e.razorpay_payment_id,
        "result": e.result,
        "failure_reason": e.failure_reason,
        "metadata": e.metadata_json,
    }


@router.get("")
async def list_audit_events(
    merchant_id: str | None = None,
    resource_id: str | None = None,
    limit: int = Query(default=100, ge=1, le=500),
    user: User = Depends(current_user),
    db: AsyncSession = Depends(get_db),
):
    if resource_id:
        # Timeline for one checkout/order. Filtered to this user's own events so
        # a guessed resource_id can't leak another user's ledger.
        events = await list_for_transaction(db, resource_id=resource_id)
        events = [e for e in events if e.user_id == user.id]
    elif merchant_id:
        merchant = await db.get(Merchant, merchant_id)
        if merchant is None:
            raise NotFoundError(f"merchant {merchant_id} not found", merchant_id=merchant_id)
        require_ownership(
            user.id,
            resource_user_id=merchant.owner_user_id,
            resource_type="merchant",
            resource_id=merchant_id,
        )
        events = await list_for_merchant(db, merchant_id=merchant_id, limit=limit)
    else:
        events = await list_for_user(db, user_id=user.id, limit=limit)

    return [_event_payload(e) for e in events[:limit]]
