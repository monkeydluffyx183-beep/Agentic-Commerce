"""Append-only audit ledger writer/reader.

`record()` is the single write path for AuditEvent rows -- every module that
performs a consequential action (tool call, policy evaluation, webhook,
reconciliation) calls this instead of constructing AuditEvent directly, so the
required-field contract (prompt.md s31) is enforced in one place.
"""
from __future__ import annotations

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from agent_commerce.db.models import AuditEvent


async def record(
    session: AsyncSession,
    *,
    request_id: str,
    action: str,
    result: str,
    session_id: str | None = None,
    user_id: str | None = None,
    agent_id: str | None = None,
    merchant_id: str | None = None,
    source: str = "sdk",
    resource_type: str | None = None,
    resource_id: str | None = None,
    input_hash: str | None = None,
    policy_version: int | None = None,
    policy_decision: str | None = None,
    approval_id: str | None = None,
    shopify_resource_id: str | None = None,
    razorpay_order_id: str | None = None,
    razorpay_payment_id: str | None = None,
    failure_reason: str | None = None,
    metadata: dict | None = None,
) -> AuditEvent:
    event = AuditEvent(
        request_id=request_id,
        session_id=session_id,
        user_id=user_id,
        agent_id=agent_id,
        merchant_id=merchant_id,
        source=source,
        action=action,
        resource_type=resource_type,
        resource_id=resource_id,
        input_hash=input_hash,
        policy_version=policy_version,
        policy_decision=policy_decision,
        approval_id=approval_id,
        shopify_resource_id=shopify_resource_id,
        razorpay_order_id=razorpay_order_id,
        razorpay_payment_id=razorpay_payment_id,
        result=result,
        failure_reason=failure_reason,
        metadata_json=metadata or {},
    )
    session.add(event)
    await session.flush()
    return event


async def list_for_user(session: AsyncSession, *, user_id: str, limit: int = 100) -> list[AuditEvent]:
    rows = await session.scalars(
        select(AuditEvent).where(AuditEvent.user_id == user_id).order_by(AuditEvent.timestamp.desc()).limit(limit)
    )
    return list(rows)


async def list_for_merchant(session: AsyncSession, *, merchant_id: str, limit: int = 200) -> list[AuditEvent]:
    rows = await session.scalars(
        select(AuditEvent)
        .where(AuditEvent.merchant_id == merchant_id)
        .order_by(AuditEvent.timestamp.desc())
        .limit(limit)
    )
    return list(rows)


async def list_for_transaction(session: AsyncSession, *, resource_id: str) -> list[AuditEvent]:
    """Timeline for a single checkout/order (prompt.md s44)."""
    rows = await session.scalars(
        select(AuditEvent).where(AuditEvent.resource_id == resource_id).order_by(AuditEvent.timestamp.asc())
    )
    return list(rows)
