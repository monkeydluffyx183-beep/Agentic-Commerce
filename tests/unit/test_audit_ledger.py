"""Unit tests for audit/ledger.py (prompt.md s31): record() persists the
documented fields, and list_for_transaction returns events for a resource_id
in ascending timestamp order.
"""
from __future__ import annotations

import asyncio

import pytest
from agent_commerce.audit.ledger import list_for_merchant, list_for_transaction, list_for_user, record


@pytest.mark.asyncio
async def test_record_persists_documented_fields(db_session, identity_factory):
    ctx = await identity_factory.build_context()

    event = await record(
        db_session,
        request_id="req-abc",
        session_id=ctx.session_id,
        user_id=ctx.user_id,
        agent_id=ctx.agent_id,
        merchant_id=ctx.merchant_id,
        source="mcp",
        action="TOOL_SEARCH_CATALOG",
        resource_type="product",
        resource_id="product-1",
        input_hash="hash-1",
        policy_version=1,
        policy_decision="ALLOW",
        approval_id=None,
        shopify_resource_id="gid://shopify/Product/1",
        razorpay_order_id=None,
        razorpay_payment_id=None,
        result="success",
        failure_reason=None,
        metadata={"query": "hoodie"},
    )

    assert event.id is not None
    assert event.request_id == "req-abc"
    assert event.session_id == ctx.session_id
    assert event.user_id == ctx.user_id
    assert event.agent_id == ctx.agent_id
    assert event.merchant_id == ctx.merchant_id
    assert event.source == "mcp"
    assert event.action == "TOOL_SEARCH_CATALOG"
    assert event.resource_type == "product"
    assert event.resource_id == "product-1"
    assert event.input_hash == "hash-1"
    assert event.policy_version == 1
    assert event.policy_decision == "ALLOW"
    assert event.shopify_resource_id == "gid://shopify/Product/1"
    assert event.result == "success"
    assert event.failure_reason is None
    assert event.metadata_json == {"query": "hoodie"}
    assert event.timestamp is not None


@pytest.mark.asyncio
async def test_list_for_transaction_returns_ascending_timestamp_order(db_session, identity_factory):
    ctx = await identity_factory.build_context()
    resource_id = "checkout-timeline-1"

    for i, action in enumerate(["CHECKOUT_CREATED", "POLICY_EVALUATED", "APPROVAL_REQUESTED"]):
        await record(
            db_session,
            request_id=f"req-{i}",
            user_id=ctx.user_id,
            agent_id=ctx.agent_id,
            merchant_id=ctx.merchant_id,
            source="mcp",
            action=action,
            resource_type="checkout",
            resource_id=resource_id,
            result="success",
        )
        await asyncio.sleep(0.01)  # ensure distinct timestamps across DB inserts

    events = await list_for_transaction(db_session, resource_id=resource_id)
    assert [e.action for e in events] == ["CHECKOUT_CREATED", "POLICY_EVALUATED", "APPROVAL_REQUESTED"]
    timestamps = [e.timestamp for e in events]
    assert timestamps == sorted(timestamps)


@pytest.mark.asyncio
async def test_list_for_transaction_only_returns_events_for_that_resource(db_session, identity_factory):
    ctx = await identity_factory.build_context()

    await record(
        db_session, request_id="r1", user_id=ctx.user_id, source="mcp", action="CHECKOUT_CREATED",
        resource_type="checkout", resource_id="checkout-A", result="success",
    )
    await record(
        db_session, request_id="r2", user_id=ctx.user_id, source="mcp", action="CHECKOUT_CREATED",
        resource_type="checkout", resource_id="checkout-B", result="success",
    )

    events_a = await list_for_transaction(db_session, resource_id="checkout-A")
    assert len(events_a) == 1
    assert events_a[0].resource_id == "checkout-A"


@pytest.mark.asyncio
async def test_list_for_user_and_list_for_merchant_filter_correctly(db_session, identity_factory):
    ctx_a = await identity_factory.build_context()
    ctx_b = await identity_factory.build_context()

    await record(
        db_session, request_id="r1", user_id=ctx_a.user_id, merchant_id=ctx_a.merchant_id,
        source="mcp", action="TOOL_SEARCH_CATALOG", result="success",
    )
    await record(
        db_session, request_id="r2", user_id=ctx_b.user_id, merchant_id=ctx_b.merchant_id,
        source="mcp", action="TOOL_SEARCH_CATALOG", result="success",
    )

    user_a_events = await list_for_user(db_session, user_id=ctx_a.user_id)
    assert all(e.user_id == ctx_a.user_id for e in user_a_events)
    assert len(user_a_events) >= 1

    merchant_a_events = await list_for_merchant(db_session, merchant_id=ctx_a.merchant_id)
    assert all(e.merchant_id == ctx_a.merchant_id for e in merchant_a_events)
    assert len(merchant_a_events) >= 1
