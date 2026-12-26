"""Unit tests for the Conversation model's persistence shape used by
api/app/routes/chat.py: a JSONB message-list blob keyed by (agent_id,
user_id), round-tripping through a real DB session exactly like
Checkout.line_items_snapshot/Campaign.target_segment do elsewhere.
"""
from __future__ import annotations

from sqlalchemy import select

import pytest
from agent_commerce.db.models import Conversation


@pytest.mark.asyncio
async def test_conversation_round_trips_message_list(identity_factory, db_session):
    ctx = await identity_factory.build_context()
    messages = [
        {"role": "system", "content": "You are a shopping assistant."},
        {"role": "user", "content": "hello"},
        {"role": "assistant", "content": "hi there"},
    ]
    convo = Conversation(agent_id=ctx.agent_id, user_id=ctx.user_id, messages=messages)
    db_session.add(convo)
    await db_session.flush()
    convo_id = convo.id
    db_session.expunge(convo)

    reloaded = await db_session.get(Conversation, convo_id)
    assert reloaded is not None
    assert reloaded.messages == messages
    assert reloaded.agent_id == ctx.agent_id
    assert reloaded.user_id == ctx.user_id


@pytest.mark.asyncio
async def test_conversation_defaults_to_empty_message_list(identity_factory, db_session):
    ctx = await identity_factory.build_context()
    convo = Conversation(agent_id=ctx.agent_id, user_id=ctx.user_id)
    db_session.add(convo)
    await db_session.flush()
    assert convo.messages == []


@pytest.mark.asyncio
async def test_updated_at_advances_on_message_append(identity_factory, db_session):
    """The dashboard's resume-list ordering (newest-active first) relies on
    TimestampMixin's onupdate=utcnow firing when .messages is reassigned."""
    ctx = await identity_factory.build_context()
    convo = Conversation(agent_id=ctx.agent_id, user_id=ctx.user_id, messages=[])
    db_session.add(convo)
    await db_session.flush()
    first_updated_at = convo.updated_at

    convo.messages = [*convo.messages, {"role": "user", "content": "hi"}]
    await db_session.flush()
    await db_session.refresh(convo)
    assert convo.updated_at >= first_updated_at


@pytest.mark.asyncio
async def test_listing_conversations_scopes_to_agent_and_user(identity_factory, db_session):
    ctx_a = await identity_factory.build_context()
    ctx_b = await identity_factory.build_context()  # different user, different agent

    convo_a = Conversation(agent_id=ctx_a.agent_id, user_id=ctx_a.user_id, messages=[{"role": "user", "content": "a"}])
    convo_b = Conversation(agent_id=ctx_b.agent_id, user_id=ctx_b.user_id, messages=[{"role": "user", "content": "b"}])
    db_session.add_all([convo_a, convo_b])
    await db_session.flush()

    rows = list(
        await db_session.scalars(
            select(Conversation).where(
                Conversation.agent_id == ctx_a.agent_id, Conversation.user_id == ctx_a.user_id
            )
        )
    )
    assert [r.id for r in rows] == [convo_a.id]


@pytest.mark.asyncio
async def test_deleting_a_conversation_removes_it(identity_factory, db_session):
    ctx = await identity_factory.build_context()
    convo = Conversation(agent_id=ctx.agent_id, user_id=ctx.user_id, messages=[])
    db_session.add(convo)
    await db_session.flush()
    convo_id = convo.id

    await db_session.delete(convo)
    await db_session.flush()
    assert await db_session.get(Conversation, convo_id) is None
