"""DB-backed support service: tickets, ownership, audit.

The pure half (classify/gate/draft) lives in graph.py+policy.py; this module
is the impure half and follows the same rules as commerce/*:

* Scope + ownership are re-checked here (defense in depth behind the MCP
  dispatcher's scope check): a ticket is readable only by the user who
  raised it through their own grant, exactly like a cart or checkout.
* An ESCALATE outcome persists a ticket only when the caller's grant holds
  ``support:write``. With ``support:read`` alone the caller gets the
  escalated reply plus a ticket draft and must call
  ``create_support_ticket`` explicitly -- least privilege, and the same
  propose/approve split the commerce flow uses for payments.
* Agents can raise and read tickets; they can never resolve one. Status
  transitions happen only in :func:`update_ticket` (REST/dashboard, merchant
  owner = human admin), enforced against SUPPORT_TICKET_TRANSITIONS.
* Every outcome writes audit events (SUPPORT_ASKED always;
  SUPPORT_TICKET_CREATED / SUPPORT_ESCALATED when a ticket is raised), so
  support decisions are reconstructable from the ledger like policy
  decisions are.
"""
from __future__ import annotations

from decimal import Decimal
from typing import Any

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from agent_commerce.audit import events as audit_events
from agent_commerce.audit.ledger import record as audit_record
from agent_commerce.commerce import orders as orders_svc
from agent_commerce.config import AppConfig
from agent_commerce.core.errors import (
    AgentCommerceError,
    InvalidStateTransitionError,
    NotFoundError,
    ValidationError,
)
from agent_commerce.core.types import (
    SUPPORT_TICKET_TRANSITIONS,
    RequestContext,
    Scope,
    SupportTicketStatus,
)
from agent_commerce.db.base import utcnow
from agent_commerce.db.models import Merchant, SupportTicket, User
from agent_commerce.identity.grants import require_ownership, require_scope
from agent_commerce.security.idempotency import hash_payload, idempotent
from agent_commerce.support.classifier import IntentClassifier
from agent_commerce.support.graph import SupportWorkflow
from agent_commerce.support.policy import SupportDecisionPolicy
from agent_commerce.support.retrieval import GroundedSupportStore
from agent_commerce.support.taxonomy import INTENT_LABELS, SupportIntent

_PRIORITY_BY_RISK = {"high": "high", "medium": "normal", "low": "low"}

_CLASSIFIER: IntentClassifier | None = None
_STORE: GroundedSupportStore | None = None


def _default_workflow(config: AppConfig | None) -> SupportWorkflow:
    """Lazily-built shared workflow (classifier/store are stateless reads)."""
    global _CLASSIFIER, _STORE
    _CLASSIFIER = _CLASSIFIER or IntentClassifier()
    _STORE = _STORE or GroundedSupportStore.from_default()
    if config is not None:
        policy = SupportDecisionPolicy(
            confidence_threshold=config.support.confidence_threshold,
            retrieval_threshold=config.support.retrieval_threshold,
        )
    else:
        policy = SupportDecisionPolicy()
    return SupportWorkflow(classifier=_CLASSIFIER, store=_STORE, policy=policy)


def serialize_ticket(ticket: SupportTicket) -> dict:
    return {
        "ticket_id": ticket.id,
        "merchant_id": ticket.merchant_id,
        "user_id": ticket.user_id,
        "agent_id": ticket.agent_id,
        "order_id": ticket.order_id,
        "subject": ticket.subject,
        "message": ticket.message,
        "intent": ticket.intent,
        "intent_label": _intent_label(ticket.intent),
        "status": ticket.status.value if isinstance(ticket.status, SupportTicketStatus) else str(ticket.status),
        "priority": ticket.priority,
        "source_action": ticket.source_action,
        "policy_reason": ticket.policy_reason,
        "intent_confidence": float(ticket.intent_confidence) if ticket.intent_confidence is not None else None,
        "resolution_note": ticket.resolution_note,
        "resolved_by_user_id": ticket.resolved_by_user_id,
        "resolved_at": ticket.resolved_at.isoformat() if ticket.resolved_at else None,
        "details": ticket.details or {},
        "created_at": ticket.created_at.isoformat() if ticket.created_at else None,
        "updated_at": ticket.updated_at.isoformat() if ticket.updated_at else None,
    }


def _intent_label(value: str) -> str:
    try:
        return INTENT_LABELS[SupportIntent(value)]
    except ValueError:
        return value


def _subject_for(message: str, intent: SupportIntent) -> str:
    label = INTENT_LABELS[intent]
    snippet = " ".join(message.split())[:80]
    subject = f"{label}: {snippet}"
    return subject[:255]


async def _verified_order_facts(
    session: AsyncSession, ctx: RequestContext, order_id: str | None
) -> tuple[dict[str, Any] | None, str | None]:
    """Order facts for grounding, or (None, why-not). Never raises: a support
    answer must not fail (or leak existence) because order lookup did."""
    if order_id is None:
        return None, None
    if Scope.ORDERS_READ not in ctx.scopes:
        return None, "order facts not attached: grant lacks orders:read"
    try:
        order = await orders_svc.get_order(session, ctx, order_id=order_id)
    except AgentCommerceError:
        # Missing or someone else's order: indistinguishable by design.
        return None, "order facts not attached: order not found for this user"
    status = order.status.value if hasattr(order.status, "value") else str(order.status)
    return {"order_id": order.id, "status": status.replace("_", " ")}, None


async def _persist_ticket(
    session: AsyncSession,
    ctx: RequestContext,
    *,
    message: str,
    intent: SupportIntent,
    source_action: str,
    policy_reason: str | None,
    intent_confidence: float | None,
    risk_level: str,
    evidence: list[str],
    order_id: str | None,
    subject: str | None,
) -> SupportTicket:
    ticket = SupportTicket(
        merchant_id=ctx.merchant_id,
        user_id=ctx.user_id,
        agent_id=ctx.agent_id or None,
        order_id=order_id,
        subject=subject or _subject_for(message, intent),
        message=message,
        intent=intent.value,
        source_action=source_action,
        priority=_PRIORITY_BY_RISK.get(risk_level, "normal"),
        status=SupportTicketStatus.OPEN,
        policy_reason=policy_reason,
        intent_confidence=Decimal(str(intent_confidence)) if intent_confidence is not None else None,
        details={"evidence_doc_ids": evidence},
    )
    session.add(ticket)
    await session.flush()
    return ticket


async def handle_support_message(
    session: AsyncSession,
    ctx: RequestContext,
    *,
    message: str,
    order_id: str | None = None,
    config: AppConfig | None = None,
    workflow: SupportWorkflow | None = None,
    idempotency_key: str | None = None,
) -> dict:
    """Run one support turn under ``ctx`` and return the grounded outcome.

    On ESCALATE with ``support:write`` a ticket is created and referenced in
    the reply; with read-only scope the reply carries ``ticket_persisted:
    false`` plus a ``ticket_draft`` for an explicit create_support_ticket.
    """
    require_scope(ctx, Scope.SUPPORT_READ)
    if idempotency_key:
        request_hash = hash_payload({"message": message, "order_id": order_id})
        async with idempotent(
            session, scope=f"support_ask:{ctx.user_id}", key=idempotency_key, request_hash=request_hash
        ) as handle:
            if handle.is_replay:
                return handle.response_snapshot  # type: ignore[return-value]
            result = await _handle_support_message_inner(
                session, ctx, message=message, order_id=order_id, config=config, workflow=workflow
            )
            handle.response_snapshot = result
            return result
    return await _handle_support_message_inner(
        session, ctx, message=message, order_id=order_id, config=config, workflow=workflow
    )


async def _handle_support_message_inner(
    session: AsyncSession,
    ctx: RequestContext,
    *,
    message: str,
    order_id: str | None,
    config: AppConfig | None,
    workflow: SupportWorkflow | None,
) -> dict:
    order_facts, order_note = await _verified_order_facts(session, ctx, order_id)
    outcome = (workflow or _default_workflow(config)).run(message, order_facts=order_facts)
    result = outcome.as_dict()
    result["order_facts_attached"] = order_facts is not None
    if order_note:
        result["order_note"] = order_note

    ticket: SupportTicket | None = None
    if outcome.ticket_required:
        if Scope.SUPPORT_WRITE in ctx.scopes:
            ticket = await _persist_ticket(
                session,
                ctx,
                message=message,
                intent=outcome.intent,
                source_action="ESCALATE",
                policy_reason=outcome.action_reason,
                intent_confidence=outcome.intent_confidence,
                risk_level=outcome.risk_level,
                evidence=outcome.evidence,
                order_id=order_facts["order_id"] if order_facts else None,
                subject=None,
            )
            result["reply"] = f"{outcome.reply} Your ticket reference is {ticket.id}."
        else:
            result["ticket_draft"] = {
                "subject": _subject_for(message, outcome.intent),
                "message": message,
                "intent": outcome.intent.value,
                "order_id": order_facts["order_id"] if order_facts else None,
            }
    result["ticket_persisted"] = ticket is not None
    result["ticket"] = serialize_ticket(ticket) if ticket is not None else None

    base = dict(
        request_id=ctx.request_id,
        session_id=ctx.session_id,
        user_id=ctx.user_id,
        agent_id=ctx.agent_id,
        merchant_id=ctx.merchant_id,
        source="mcp",
    )
    await audit_record(
        session,
        **base,
        action=audit_events.SUPPORT_ASKED,
        resource_type="support_ticket" if ticket else None,
        resource_id=ticket.id if ticket else None,
        result="success",
        metadata={
            "intent": outcome.intent.value,
            "action": outcome.action,
            "rule": outcome.rule,
            "intent_confidence": outcome.intent_confidence,
        },
    )
    if outcome.action == "AUTO_HANDLE":
        await audit_record(session, **base, action=audit_events.SUPPORT_AUTO_HANDLED, result="success",
                           metadata={"intent": outcome.intent.value})
    else:
        await audit_record(
            session, **base, action=audit_events.SUPPORT_ESCALATED,
            resource_type="support_ticket", resource_id=ticket.id if ticket else None,
            result="success", metadata={"intent": outcome.intent.value, "rule": outcome.rule},
        )
    if ticket is not None:
        await audit_record(
            session, **base, action=audit_events.SUPPORT_TICKET_CREATED,
            resource_type="support_ticket", resource_id=ticket.id, result="success",
            metadata={"intent": outcome.intent.value, "source_action": "ESCALATE"},
        )
    return result


async def create_support_ticket(
    session: AsyncSession,
    ctx: RequestContext,
    *,
    message: str,
    subject: str | None = None,
    intent: str | None = None,
    order_id: str | None = None,
    idempotency_key: str | None = None,
) -> dict:
    """Explicitly raise a ticket (requires support:write)."""
    require_scope(ctx, Scope.SUPPORT_WRITE)
    if idempotency_key:
        request_hash = hash_payload(
            {"message": message, "subject": subject, "intent": intent, "order_id": order_id}
        )
        async with idempotent(
            session, scope=f"support_create_ticket:{ctx.user_id}", key=idempotency_key, request_hash=request_hash
        ) as handle:
            if handle.is_replay:
                return handle.response_snapshot  # type: ignore[return-value]
            result = await _create_support_ticket_inner(
                session, ctx, message=message, subject=subject, intent=intent, order_id=order_id
            )
            handle.response_snapshot = result
            return result
    return await _create_support_ticket_inner(
        session, ctx, message=message, subject=subject, intent=intent, order_id=order_id
    )


async def _create_support_ticket_inner(
    session: AsyncSession,
    ctx: RequestContext,
    *,
    message: str,
    subject: str | None,
    intent: str | None,
    order_id: str | None,
) -> dict:
    if intent is not None:
        try:
            parsed = SupportIntent(intent)
        except ValueError:
            parsed = SupportIntent.UNKNOWN
        confidence: float | None = None
    else:
        global _CLASSIFIER
        _CLASSIFIER = _CLASSIFIER or IntentClassifier()
        classified = _CLASSIFIER.predict_one(message)
        parsed, confidence = classified.intent, classified.confidence
    order_facts, _ = await _verified_order_facts(session, ctx, order_id)
    ticket = await _persist_ticket(
        session,
        ctx,
        message=message,
        intent=parsed,
        source_action="MANUAL",
        policy_reason="Explicitly raised by the customer via their support agent.",
        intent_confidence=confidence,
        risk_level="low",
        evidence=[],
        # Only a verified-owned order id is stored; an unverified id from the
        # request body is dropped rather than persisted as a foreign key.
        order_id=order_facts["order_id"] if order_facts else None,
        subject=subject,
    )
    await audit_record(
        session,
        request_id=ctx.request_id,
        session_id=ctx.session_id,
        user_id=ctx.user_id,
        agent_id=ctx.agent_id,
        merchant_id=ctx.merchant_id,
        source="mcp",
        action=audit_events.SUPPORT_TICKET_CREATED,
        resource_type="support_ticket",
        resource_id=ticket.id,
        result="success",
        metadata={"intent": parsed.value, "source_action": "MANUAL"},
    )
    return serialize_ticket(ticket)


async def _load_owned_ticket(session: AsyncSession, ctx: RequestContext, ticket_id: str) -> SupportTicket:
    ticket = await session.get(SupportTicket, ticket_id)
    if ticket is None:
        raise NotFoundError(f"support ticket {ticket_id} not found", support_ticket_id=ticket_id)
    require_ownership(
        ctx.user_id, resource_user_id=ticket.user_id, resource_type="support_ticket", resource_id=ticket_id
    )
    return ticket


async def get_support_ticket(session: AsyncSession, ctx: RequestContext, *, ticket_id: str) -> dict:
    require_scope(ctx, Scope.SUPPORT_READ)
    return serialize_ticket(await _load_owned_ticket(session, ctx, ticket_id))


async def list_support_tickets(
    session: AsyncSession, ctx: RequestContext, *, status: str | None = None, limit: int = 50
) -> list[dict]:
    """The caller's own tickets only -- the grant's user is the boundary."""
    require_scope(ctx, Scope.SUPPORT_READ)
    stmt = (
        select(SupportTicket)
        .where(SupportTicket.user_id == ctx.user_id)
        .order_by(SupportTicket.created_at.desc())
        .limit(limit)
    )
    if status is not None:
        try:
            parsed_status = SupportTicketStatus(status)
        except ValueError:
            raise ValidationError(f"unknown support ticket status {status!r}", status=status) from None
        stmt = stmt.where(SupportTicket.status == parsed_status)
    rows = await session.scalars(stmt)
    return [serialize_ticket(t) for t in rows]


async def update_ticket(
    session: AsyncSession,
    *,
    acting_user: User,
    request_id: str,
    ticket_id: str,
    status: SupportTicketStatus,
    resolution_note: str | None = None,
) -> dict:
    """Human-admin ticket update (REST/dashboard). The merchant's owner only.

    An agent ctx can never call this: it takes the authenticated dashboard
    ``User``, not a RequestContext, and checks merchant ownership -- the
    same owner-only shape as campaign approval in commerce/growth.py.
    """
    ticket = await session.get(SupportTicket, ticket_id)
    merchant = await session.get(Merchant, ticket.merchant_id) if ticket else None
    if ticket is None or merchant is None or merchant.owner_user_id != acting_user.id:
        raise NotFoundError(f"support ticket {ticket_id} not found", support_ticket_id=ticket_id)
    current = ticket.status if isinstance(ticket.status, SupportTicketStatus) else SupportTicketStatus(str(ticket.status))
    if status not in SUPPORT_TICKET_TRANSITIONS.get(current, set()):
        raise InvalidStateTransitionError(
            f"cannot transition support ticket {ticket_id} from {current.value} to {status.value}",
            support_ticket_id=ticket_id,
        )
    ticket.status = status
    if resolution_note is not None:
        ticket.resolution_note = resolution_note
    if status in {SupportTicketStatus.RESOLVED, SupportTicketStatus.CLOSED}:
        ticket.resolved_by_user_id = acting_user.id
        ticket.resolved_at = utcnow()
    await session.flush()
    await audit_record(
        session,
        request_id=request_id,
        user_id=acting_user.id,
        merchant_id=ticket.merchant_id,
        source="api",
        action=audit_events.SUPPORT_TICKET_UPDATED,
        resource_type="support_ticket",
        resource_id=ticket.id,
        result="success",
        metadata={"status": status.value},
    )
    return serialize_ticket(ticket)

