"""Transaction list + detail with full audit timeline (prompt.md s43/s44).

Every section of the detail response is read from stored state -- the timeline is
the real ordered AuditEvent list for `resource_id == checkout_id`
(audit/ledger.py:list_for_transaction), which is exactly the sequence
mcp/tools.py and razorpay/reconciliation.py wrote as the transaction happened.
"""
from __future__ import annotations

from agent_commerce.audit.ledger import list_for_transaction
from agent_commerce.core.errors import NotFoundError
from agent_commerce.core.types import CheckoutStatus, money_str
from agent_commerce.db.models import (
    Agent,
    Approval,
    Checkout,
    Merchant,
    Order,
    Payment,
    Product,
    ProductVariant,
    RazorpayOrderRecord,
    User,
)
from fastapi import APIRouter, Depends
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from api.app.deps import current_user, get_db

router = APIRouter()


def _summary(checkout: Checkout, merchant_name: str | None) -> dict:
    return {
        "checkout_id": checkout.id,
        "merchant_id": checkout.merchant_id,
        "merchant_name": merchant_name,
        "status": checkout.status.value.lower(),
        "total_amount": money_str(checkout.total_amount),
        "currency": checkout.currency,
        "created_at": checkout.created_at.isoformat(),
    }


@router.get("")
async def list_transactions(
    status: str | None = None,
    merchant_id: str | None = None,
    user: User = Depends(current_user),
    db: AsyncSession = Depends(get_db),
):
    query = select(Checkout).where(Checkout.user_id == user.id)
    if merchant_id:
        query = query.where(Checkout.merchant_id == merchant_id)
    if status:
        try:
            query = query.where(Checkout.status == CheckoutStatus(status.upper()))
        except ValueError:
            return []
    rows = list(await db.scalars(query.order_by(Checkout.created_at.desc()).limit(200)))

    names: dict[str, str | None] = {}
    for c in rows:
        if c.merchant_id not in names:
            merchant = await db.get(Merchant, c.merchant_id)
            names[c.merchant_id] = merchant.name if merchant else None
    return [_summary(c, names.get(c.merchant_id)) for c in rows]


@router.get("/{checkout_id}")
async def get_transaction_detail(
    checkout_id: str, user: User = Depends(current_user), db: AsyncSession = Depends(get_db)
):
    checkout = await db.get(Checkout, checkout_id)
    if checkout is None or checkout.user_id != user.id:
        raise NotFoundError(f"checkout {checkout_id} not found", checkout_id=checkout_id)

    merchant = await db.get(Merchant, checkout.merchant_id)
    agent = await db.get(Agent, checkout.agent_id)
    order = await db.scalar(select(Order).where(Order.checkout_id == checkout_id))
    payment = await db.scalar(
        select(Payment).where(Payment.checkout_id == checkout_id).order_by(Payment.created_at.desc())
    )
    rp_order = await db.scalar(
        select(RazorpayOrderRecord).where(RazorpayOrderRecord.checkout_id == checkout_id)
    )
    approval = await db.scalar(
        select(Approval).where(Approval.checkout_id == checkout_id).order_by(Approval.created_at.desc())
    )

    line_items: list[dict] = []
    for line in checkout.line_items_snapshot:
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
                "variant_id": variant_id,
                "quantity": line.get("quantity"),
                "unit_price": money_str(line["unit_price"]) if line.get("unit_price") is not None else None,
            }
        )

    events = await list_for_transaction(db, resource_id=checkout_id)

    return {
        "checkout_id": checkout.id,
        "status": checkout.status.value.lower(),
        "total_amount": money_str(checkout.total_amount),
        "amount": money_str(checkout.total_amount),
        "currency": checkout.currency,
        "user": {"user_id": user.id, "email": user.email, "display_name": user.display_name},
        "agent": {"agent_id": agent.id, "name": agent.name} if agent else None,
        "merchant": {"merchant_id": checkout.merchant_id, "name": merchant.name if merchant else None},
        "checkout": {
            "checkout_id": checkout.id,
            "status": checkout.status.value,
            "subtotal_amount": money_str(checkout.subtotal_amount),
            "tax_amount": money_str(checkout.tax_amount),
            "shipping_amount": money_str(checkout.shipping_amount),
            "total_amount": money_str(checkout.total_amount),
            "currency": checkout.currency,
            "category": checkout.category,
            "fingerprint": checkout.fingerprint,
            "line_items": line_items,
            "expires_at": checkout.expires_at.isoformat() if checkout.expires_at else None,
        },
        "policy": (
            {
                "policy_version": approval.policy_version,
                "reason_codes": list(approval.reason_codes),
                "evidence": approval.evidence,
            }
            if approval
            else {"policy_version": None, "note": "auto-approved within policy (no approval row)"}
        ),
        "approval": (
            {
                "approval_id": approval.id,
                "status": approval.status.value,
                "amount": money_str(approval.amount),
                "currency": approval.currency,
                "checkout_fingerprint": approval.checkout_fingerprint,
                "decided_at": approval.decided_at.isoformat() if approval.decided_at else None,
            }
            if approval
            else None
        ),
        "shopify": {
            "draft_order_id": checkout.shopify_draft_order_id,
            "order_id": order.shopify_order_id if order else None,
            "order_status": order.status.value if order else None,
        },
        "razorpay": {
            "order_id": rp_order.razorpay_order_id if rp_order else None,
            "payment_id": payment.razorpay_payment_id if payment else None,
            "payment_status": payment.status.value if payment else None,
            "amount_minor_units": payment.amount_minor_units if payment else None,
            "failure_reason": payment.failure_reason if payment else None,
        },
        "timeline": [
            {
                "id": e.id,
                "timestamp": e.timestamp.isoformat(),
                "action": e.action,
                "source": e.source,
                "resource_type": e.resource_type,
                "resource_id": e.resource_id,
                "policy_version": e.policy_version,
                "policy_decision": e.policy_decision,
                "result": e.result,
                "failure_reason": e.failure_reason,
                "metadata": e.metadata_json,
            }
            for e in events
        ],
    }
