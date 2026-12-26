"""Support tools through the real MCP dispatcher (DB-backed).

Covers the integration contract: support_ask auto-handles routine questions
and escalates sensitive ones to a persisted ticket *only* under
support:write; ticket reads are ownership-checked like carts/orders;
support scopes and shopper/money scopes are disjoint in both directions;
and only a human merchant owner can move a ticket's status.
"""
from __future__ import annotations

import pytest
from agent_commerce.config import get_config
from agent_commerce.core.errors import (
    AuthorizationError,
    InvalidStateTransitionError,
    NotFoundError,
    ScopeError,
)
from agent_commerce.core.types import Scope, SupportTicketStatus
from agent_commerce.db.models import User
from agent_commerce.mcp.tools import execute_tool
from agent_commerce.support import service as support_svc


async def _call(db_session, fake_shopify, fake_razorpay, ctx, tool_name, raw_arguments):
    return await execute_tool(
        db_session,
        shopify=fake_shopify,
        razorpay=fake_razorpay,
        config=get_config(),
        ctx=ctx,
        tool_name=tool_name,
        raw_arguments=raw_arguments,
    )


SUPPORT_SCOPES = [Scope.SUPPORT_READ, Scope.SUPPORT_WRITE]


@pytest.mark.asyncio
async def test_support_ask_auto_handles_praise_without_ticket(
    identity_factory, db_session, fake_shopify, fake_razorpay
):
    ctx = await identity_factory.build_context(scopes=SUPPORT_SCOPES)
    result = await _call(db_session, fake_shopify, fake_razorpay, ctx, "support_ask",
                         {"message": "Thank you so much, amazing service!"})
    assert result["action"] == "AUTO_HANDLE"
    assert result["intent"] == "praise"
    assert result["ticket_persisted"] is False
    assert result["ticket"] is None


@pytest.mark.asyncio
async def test_support_ask_escalates_legal_and_persists_ticket_with_write_scope(
    identity_factory, db_session, fake_shopify, fake_razorpay
):
    ctx = await identity_factory.build_context(scopes=SUPPORT_SCOPES)
    result = await _call(db_session, fake_shopify, fake_razorpay, ctx, "support_ask",
                         {"message": "I will file a chargeback, my lawyer will handle this"})
    assert result["action"] == "ESCALATE"
    assert result["ticket_persisted"] is True
    ticket = result["ticket"]
    assert ticket["status"] == "open"
    assert ticket["priority"] == "high"
    assert ticket["intent"] == "legal_or_dispute"
    assert ticket["ticket_id"] in result["reply"]

    fetched = await _call(db_session, fake_shopify, fake_razorpay, ctx, "get_support_ticket",
                          {"ticket_id": ticket["ticket_id"]})
    assert fetched["ticket_id"] == ticket["ticket_id"]

    listed = await _call(db_session, fake_shopify, fake_razorpay, ctx, "list_support_tickets", {})
    assert listed["count"] == 1


@pytest.mark.asyncio
async def test_read_only_support_grant_gets_draft_not_a_ticket(
    identity_factory, db_session, fake_shopify, fake_razorpay
):
    """Least privilege: support:read alone must NOT create tickets -- it gets
    the escalated reply + a draft, and create_support_ticket is scope-denied."""
    ctx = await identity_factory.build_context(scopes=[Scope.SUPPORT_READ])
    result = await _call(db_session, fake_shopify, fake_razorpay, ctx, "support_ask",
                         {"message": "Please refund my payment, I want my money back"})
    assert result["action"] == "ESCALATE"
    assert result["ticket_persisted"] is False
    assert result["ticket_draft"]["intent"] == "refund_request"

    with pytest.raises(ScopeError):
        await _call(db_session, fake_shopify, fake_razorpay, ctx, "create_support_ticket",
                    {"message": "Please refund my payment"})


@pytest.mark.asyncio
async def test_create_support_ticket_explicit_and_idempotent(
    identity_factory, db_session, fake_shopify, fake_razorpay
):
    ctx = await identity_factory.build_context(scopes=SUPPORT_SCOPES)
    args = {"message": "My parcel never arrived", "idempotency_key": "ticket-req-1"}
    first = await _call(db_session, fake_shopify, fake_razorpay, ctx, "create_support_ticket", args)
    replay = await _call(db_session, fake_shopify, fake_razorpay, ctx, "create_support_ticket", args)
    assert replay["ticket_id"] == first["ticket_id"]  # retry replays, never duplicates

    listed = await _call(db_session, fake_shopify, fake_razorpay, ctx, "list_support_tickets", {"status": "open"})
    assert listed["count"] == 1


@pytest.mark.asyncio
async def test_shopper_grant_cannot_reach_support_tools(
    identity_factory, db_session, fake_shopify, fake_razorpay
):
    ctx = await identity_factory.build_context()  # default shopper scopes
    with pytest.raises(ScopeError):
        await _call(db_session, fake_shopify, fake_razorpay, ctx, "support_ask",
                    {"message": "Where is my order?"})


@pytest.mark.asyncio
async def test_support_grant_cannot_move_money(
    identity_factory, db_session, fake_shopify, fake_razorpay
):
    """The disjoint-scopes promise, money direction: a support agent holds no
    payment scope, so complete_checkout is denied before any checkout lookup."""
    ctx = await identity_factory.build_context(scopes=SUPPORT_SCOPES)
    with pytest.raises(ScopeError):
        await _call(db_session, fake_shopify, fake_razorpay, ctx, "complete_checkout",
                    {"checkout_id": "fake-id"})


@pytest.mark.asyncio
async def test_cross_user_ticket_access_denied(
    identity_factory, db_session, fake_shopify, fake_razorpay
):
    owner_ctx = await identity_factory.build_context(scopes=SUPPORT_SCOPES)
    ticket = await _call(db_session, fake_shopify, fake_razorpay, owner_ctx, "create_support_ticket",
                         {"message": "My order never arrived"})
    other_ctx = await identity_factory.build_context(scopes=SUPPORT_SCOPES)
    with pytest.raises(AuthorizationError):
        await _call(db_session, fake_shopify, fake_razorpay, other_ctx, "get_support_ticket",
                    {"ticket_id": ticket["ticket_id"]})
    # ...and the other user's list never contains it.
    listed = await _call(db_session, fake_shopify, fake_razorpay, other_ctx, "list_support_tickets", {})
    assert listed["count"] == 0


@pytest.mark.asyncio
async def test_support_ask_with_unknown_order_id_degrades_safely(
    identity_factory, db_session, fake_shopify, fake_razorpay
):
    """Order facts attach only after ownership verification; a bogus/foreign
    order id yields no facts (and no existence leak), never an exception."""
    ctx = await identity_factory.build_context(scopes=[*SUPPORT_SCOPES, Scope.ORDERS_READ])
    result = await _call(db_session, fake_shopify, fake_razorpay, ctx, "support_ask",
                         {"message": "Where is my order?", "order_id": "does-not-exist"})
    assert result["action"] == "AUTO_HANDLE"
    assert result["order_facts_attached"] is False


@pytest.mark.asyncio
async def test_only_merchant_owner_can_resolve_ticket(
    identity_factory, db_session, fake_shopify, fake_razorpay
):
    ctx = await identity_factory.build_context(scopes=SUPPORT_SCOPES)
    ticket = await _call(db_session, fake_shopify, fake_razorpay, ctx, "support_ask",
                         {"message": "I want to complain about your rude delivery agent"})
    ticket_id = ticket["ticket"]["ticket_id"]
    owner = await db_session.get(User, ctx.user_id)
    assert owner is not None  # the grant's user owns the merchant in this factory

    updated = await support_svc.update_ticket(
        db_session, acting_user=owner, request_id="req-test", ticket_id=ticket_id,
        status=SupportTicketStatus.RESOLVED, resolution_note="Apologised and retrained the rider.",
    )
    assert updated["status"] == "resolved"
    assert updated["resolution_note"].startswith("Apologised")

    # RESOLVED -> OPEN is not a legal transition.
    with pytest.raises(InvalidStateTransitionError):
        await support_svc.update_ticket(
            db_session, acting_user=owner, request_id="req-test", ticket_id=ticket_id,
            status=SupportTicketStatus.OPEN,
        )

    # A different merchant owner sees NotFound (indistinguishable from missing).
    other_ctx = await identity_factory.build_context(scopes=SUPPORT_SCOPES)
    stranger = await db_session.get(User, other_ctx.user_id)
    with pytest.raises(NotFoundError):
        await support_svc.update_ticket(
            db_session, acting_user=stranger, request_id="req-test", ticket_id=ticket_id,
            status=SupportTicketStatus.CLOSED,
        )
