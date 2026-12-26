"""Chat endpoint driving the real Ollama qwen2.5:7b agent loop (prompt.md s23/s24).

This is the dashboard's window into `agent/runtime.py:run_agent_turn` -- the same
bounded loop the e2e tests exercise, and the same `mcp.tools.execute_tool` choke
point an external MCP client goes through. No business logic lives here: this
route only resolves identity, picks the grant to act under, and relays the
turn's steps back so the UI can show what the agent actually did.

Identity (prompt.md s16): the caller authenticates as a *human user* via the
`acs_session` cookie. The RequestContext handed to the agent is then built from
that user's own AgentGrant row -- so the agent runs under scopes and limits the
user really granted, never under anything supplied in the request body. A user
can only drive an agent they own, against a merchant they own.

Conversation state is client-held: the browser posts back the message list it
received, and the runtime appends to it. Nothing is persisted here, so a reload
starts a fresh turn -- deliberate for this build (no chat-history table), and
the audit ledger remains the durable record of what the agent did.
"""
from __future__ import annotations

import json
from typing import Any

from agent_commerce.agent.prompts import build_merchant_companion_system_message, build_support_system_message
from agent_commerce.agent.runtime import run_agent_turn
from agent_commerce.agent.types import ConversationState
from agent_commerce.core.types import AgentKind
from agent_commerce.identity.scopes import TOOL_REGISTRY
from agent_commerce.commerce import checkout as checkout_svc
from agent_commerce.config import AppConfig
from agent_commerce.core.errors import NotFoundError, ValidationError
from agent_commerce.core.ports import RazorpayPort, ShopifyPort
from agent_commerce.core.types import RequestContext, Scope
from agent_commerce.db.models import Agent, AgentGrant, AgentSession, Conversation, User
from agent_commerce.mcp.tools import execute_tool
from agent_commerce.razorpay.payments import get_payment_by_razorpay_order_id
from agent_commerce.razorpay.reconciliation import reconcile_from_live_fetch
from agent_commerce.razorpay.verification import verify_razorpay_payment_signature
from fastapi import APIRouter, Depends
from pydantic import BaseModel, Field
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from api.app.deps import (
    current_user,
    get_app_config,
    get_db,
    get_razorpay_port,
    get_shopify_port,
    new_request_id,
)

router = APIRouter()


class ActionRequest(BaseModel):
    """A button press in the chat UI: a specific tool with specific arguments."""

    tool: str = Field(min_length=1, max_length=64)
    arguments: dict[str, Any] = Field(default_factory=dict)
    # The conversation so far. Passed in and returned so a button press is
    # recorded in the transcript -- see run_action's docstring for why that
    # matters.
    conversation: list[dict[str, Any]] = Field(default_factory=list)
    # Persisted conversation row to update, if any -- see ChatRequest.conversation_id.
    conversation_id: str | None = Field(default=None, max_length=36)


class ConfirmPaymentRequest(BaseModel):
    """The three values Razorpay Checkout.js hands back on a successful payment."""

    checkout_id: str = Field(min_length=1, max_length=64)
    razorpay_order_id: str = Field(min_length=1, max_length=255)
    razorpay_payment_id: str = Field(min_length=1, max_length=255)
    razorpay_signature: str = Field(min_length=1, max_length=512)


class ChatRequest(BaseModel):
    message: str = Field(min_length=1, max_length=4000)
    # Prior turns, exactly as returned by this endpoint. Optional: omit to start fresh.
    # Kept for backward compatibility with a caller that manages its own
    # transcript client-side; ignored when conversation_id is given (the
    # persisted row's own .messages is authoritative in that case).
    conversation: list[dict[str, Any]] = Field(default_factory=list)
    # Id of a previously-created Conversation row to continue. Omit to start
    # a new persisted conversation (its id is returned in the response).
    conversation_id: str | None = Field(default=None, max_length=36)
    # "ollama" (default) or "groq" -- lets the frontend pick a chat LLM
    # provider per request. See agent/runtime.py:run_agent_turn.
    provider: str | None = Field(default=None, max_length=20)
    # Optional model override within the chosen provider; None uses the
    # provider's configured default (config.ollama.model / config.groq.model).
    model: str | None = Field(default=None, max_length=100)


class ConversationSummary(BaseModel):
    id: str
    updated_at: str
    preview: str


class ConversationDetail(BaseModel):
    id: str
    agent_id: str
    messages: list[dict[str, Any]]
    updated_at: str


async def _load_or_create_conversation(
    db: AsyncSession, *, conversation_id: str | None, agent_id: str, user_id: str
) -> Conversation:
    """Loads the named Conversation row (404 + ownership check if given), or
    starts a fresh one for this agent+user pairing. Ownership is checked
    against `user_id` (the RequestContext's principal, i.e. whoever is
    actually chatting) -- never trusted from anywhere else in the request."""
    if conversation_id is not None:
        conversation = await db.get(Conversation, conversation_id)
        if conversation is None or conversation.user_id != user_id or conversation.agent_id != agent_id:
            raise NotFoundError(f"conversation {conversation_id} not found", conversation_id=conversation_id)
        return conversation

    conversation = Conversation(agent_id=agent_id, user_id=user_id, messages=[])
    db.add(conversation)
    await db.flush()
    return conversation


async def _resolve_agent_context(
    db: AsyncSession, agent_id: str, user: User
) -> tuple[Agent, AgentGrant, RequestContext]:
    """Shared by the chat and action endpoints.

    Authorization model: the caller must hold an ACTIVE AgentGrant for this
    agent. That grant IS the authorization -- we deliberately do NOT require
    `agent.user_id == user.id`, because an admin creates the agent while a
    customer uses it (routes/agents.py:assign_customer issues the customer a
    grant on the admin's agent).

    The returned RequestContext is built from that grant, so its scopes and
    limits are the ceiling for everything downstream, and `ctx.user_id` is the
    grant's own `user_id` -- the customer. Carts, checkouts, approvals, and
    audit rows therefore belong to whoever is actually shopping, and one
    customer can never reach another's resources (the commerce layer's existing
    require_ownership checks do that work unchanged).

    Nothing here is read from the request body (prompt.md s16/s34).
    """
    agent = await db.get(Agent, agent_id)
    if agent is None:
        raise NotFoundError(f"agent {agent_id} not found", agent_id=agent_id)

    grant = await db.scalar(
        select(AgentGrant)
        .where(
            AgentGrant.agent_id == agent_id,
            AgentGrant.user_id == user.id,
            AgentGrant.status == "active",
        )
        .order_by(AgentGrant.created_at.desc())
    )
    if grant is None:
        raise ValidationError(
            "you do not have an active grant for this agent -- an admin must assign it to you",
            agent_id=agent_id,
        )

    session_row = await db.scalar(
        select(AgentSession).where(AgentSession.agent_grant_id == grant.id).limit(1)
    )
    ctx = RequestContext(
        user_id=grant.user_id,
        agent_id=agent.id,
        merchant_id=grant.merchant_id,
        agent_grant_id=grant.id,
        scopes=frozenset(Scope(s) for s in grant.scopes),
        session_id=session_row.id if session_row else "dashboard-chat",
        request_id=new_request_id(),
    )
    return agent, grant, ctx


@router.post("/{agent_id}/action")
async def run_action(
    agent_id: str,
    req: ActionRequest,
    user: User = Depends(current_user),
    db: AsyncSession = Depends(get_db),
    config: AppConfig = Depends(get_app_config),
    shopify: ShopifyPort = Depends(get_shopify_port),
    razorpay: RazorpayPort = Depends(get_razorpay_port),
):
    """Direct tool invocation from a UI control ("Add to cart", "Buy now").

    Deliberately does NOT go through the LLM: a button press is unambiguous
    user intent, and asking a model to re-derive it would add latency and a
    chance of it picking different arguments than the ones the user clicked.

    It still goes through `mcp.tools.execute_tool` -- the same choke point the
    agent and any external MCP client use -- so input validation, scope checks,
    ownership checks, policy evaluation, idempotency, and audit all apply
    identically (prompt.md s61: business logic exists in exactly one place).
    A button therefore cannot bypass an approval the agent would have needed.

    The call IS appended to the conversation transcript. Without that, the agent
    is blind to anything done via a button: asked "what is in my cart?" right
    after a click, it would have no cart id in context and could only ask the
    user for one -- which is exactly the confusing behaviour this avoids. The
    appended pair is shaped like a normal assistant tool_call + tool result so
    the model reads it as an action already taken in this conversation.
    """
    _agent, grant, ctx = await _resolve_agent_context(db, agent_id, user)

    result = await execute_tool(
        db,
        shopify=shopify,
        razorpay=razorpay,
        config=config,
        ctx=ctx,
        tool_name=req.tool,
        raw_arguments=req.arguments,
    )

    conversation_row = None
    if req.conversation_id is not None:
        conversation_row = await _load_or_create_conversation(
            db, conversation_id=req.conversation_id, agent_id=agent_id, user_id=ctx.user_id
        )
        conversation = list(conversation_row.messages)
    else:
        conversation = list(req.conversation)

    if conversation:
        # Only extend an already-started conversation: seeding a transcript with
        # a bare tool call and no system/user message confuses the next turn.
        conversation.append(
            {
                "role": "assistant",
                "content": "",
                "tool_calls": [
                    {"function": {"name": req.tool, "arguments": req.arguments}}
                ],
            }
        )
        conversation.append(
            {
                "role": "tool",
                "name": req.tool,
                "content": json.dumps(result, default=str),
            }
        )
        if conversation_row is not None:
            conversation_row.messages = conversation
            await db.flush()

    return {
        "tool": req.tool,
        "result": result,
        "merchant_id": grant.merchant_id,
        "conversation": conversation,
        "conversation_id": conversation_row.id if conversation_row else None,
    }


@router.post("/{agent_id}/confirm-payment")
async def confirm_payment(
    agent_id: str,
    req: ConfirmPaymentRequest,
    user: User = Depends(current_user),
    db: AsyncSession = Depends(get_db),
    config: AppConfig = Depends(get_app_config),
    shopify: ShopifyPort = Depends(get_shopify_port),
    razorpay: RazorpayPort = Depends(get_razorpay_port),
):
    """Browser callback after Razorpay Checkout.js reports a successful payment.

    Why this endpoint exists at all: on localhost Razorpay cannot reach a webhook
    URL, so the push path never fires. This is the pull path's trigger.

    Security: the browser's claim that payment succeeded is NOT trusted. The
    (order_id, payment_id, signature) triple is HMAC-verified first
    (razorpay/verification.py:verify_razorpay_payment_signature) -- a forged or
    replayed callback is rejected before anything is written. Even then the
    verified ids are only used to decide WHICH payment to reconcile; the actual
    status comes from re-fetching live Razorpay state, so a caller cannot talk
    this service into marking an unpaid order as captured (prompt.md s27: our
    Payment.status is only ever set from a verified Razorpay response).

    Reconciliation runs through the same `apply_payment_state` the webhook uses,
    so both paths agree on what a valid transition is.
    """
    _agent, _grant, ctx = await _resolve_agent_context(db, agent_id, user)

    # Ownership: raises unless this checkout belongs to the caller.
    checkout = await checkout_svc.get_checkout(db, ctx, checkout_id=req.checkout_id)

    verify_razorpay_payment_signature(
        razorpay,
        order_id=req.razorpay_order_id,
        payment_id=req.razorpay_payment_id,
        signature=req.razorpay_signature,
    )

    payment = await get_payment_by_razorpay_order_id(db, req.razorpay_order_id)
    if payment is None or payment.checkout_id != checkout.id:
        raise NotFoundError(
            "no payment found for that Razorpay order on this checkout",
            checkout_id=req.checkout_id,
            razorpay_order_id=req.razorpay_order_id,
        )

    # Record the id the signature vouched for, then let reconciliation read the
    # authoritative status from Razorpay itself.
    if not payment.razorpay_payment_id:
        payment.razorpay_payment_id = req.razorpay_payment_id
        await db.flush()

    result = await reconcile_from_live_fetch(
        db, razorpay, shopify, payment=payment, request_id=ctx.request_id
    )

    await db.refresh(payment)
    return {
        "reconciliation": result,
        "payment": {
            "payment_id": payment.id,
            "status": payment.status.value,
            "razorpay_payment_id": payment.razorpay_payment_id,
            "razorpay_order_id": payment.razorpay_order_id,
            "failure_reason": payment.failure_reason,
        },
        "checkout": {"checkout_id": checkout.id, "status": checkout.status.value},
    }


@router.post("/{agent_id}")
async def chat_with_agent(
    agent_id: str,
    req: ChatRequest,
    user: User = Depends(current_user),
    db: AsyncSession = Depends(get_db),
    config: AppConfig = Depends(get_app_config),
    shopify: ShopifyPort = Depends(get_shopify_port),
    razorpay: RazorpayPort = Depends(get_razorpay_port),
):
    agent, grant, ctx = await _resolve_agent_context(db, agent_id, user)

    # A merchant-companion agent gets its own system prompt and a tool list
    # narrowed to its own tools -- see agent/prompts.py and
    # agent/runtime.py:run_agent_turn's tool_names/system_message params.
    # This is a UX/latency choice only: execute_tool's own scope check on
    # ctx.scopes is what actually prevents a shopper agent from reaching
    # growth tools or vice versa, regardless of which tools were offered.
    if agent.kind == AgentKind.MERCHANT_COMPANION:
        tool_names = tuple(
            name for name, meta in TOOL_REGISTRY.items()
            if meta.scope.value.split(":")[0] in {"analytics", "campaign", "data"}
        )
        system_message = build_merchant_companion_system_message()
    elif agent.kind == AgentKind.SUPPORT:
        # Customer-support persona (support/ package): narrowed to the
        # support:* tools with the grounded-reply system prompt. Same note as
        # above -- execute_tool's scope check is the real boundary.
        tool_names = tuple(
            name for name, meta in TOOL_REGISTRY.items()
            if meta.scope.value.split(":")[0] == "support"
        )
        system_message = build_support_system_message()
    else:
        tool_names = None
        system_message = None

    provider = req.provider or "ollama"

    # Persisted history is authoritative once conversation_id is in play --
    # the request body's own `conversation` field is only a fallback for a
    # caller that hasn't adopted persistence yet (see ChatRequest docstring).
    conversation_row = await _load_or_create_conversation(
        db, conversation_id=req.conversation_id, agent_id=agent_id, user_id=ctx.user_id
    )
    seed_messages = conversation_row.messages if req.conversation_id else req.conversation
    conversation = ConversationState(messages=list(seed_messages))
    result = await run_agent_turn(
        db,
        shopify=shopify,
        razorpay=razorpay,
        config=config,
        ctx=ctx,
        conversation=conversation,
        user_message=req.message,
        tool_names=tool_names,
        system_message=system_message,
        provider=provider,
        model_override=req.model,
    )
    conversation_row.messages = conversation.messages
    await db.flush()

    ran_model = req.model or (config.groq.model if provider == "groq" else config.ollama.model)
    return {
        "final_response": result.final_response,
        "stopped_reason": result.stopped_reason,
        # Every tool call the agent made this turn, including denials/failures --
        # the loop never hides one (agent/types.py:AgentStepLog).
        "steps": [
            {
                "step_number": s.step_number,
                "tool_name": s.tool_name,
                "tool_input": s.tool_input,
                "tool_output": s.tool_output,
                "error": s.error,
                "duration_ms": round(s.duration_ms, 1),
            }
            for s in result.steps
        ],
        "conversation": conversation.messages,
        "conversation_id": conversation_row.id,
        "agent": {"id": agent.id, "name": agent.name},
        "merchant_id": grant.merchant_id,
        "provider": provider,
        "model": ran_model,
    }


@router.get("/{agent_id}/conversations", response_model=list[ConversationSummary])
async def list_conversations(
    agent_id: str, user: User = Depends(current_user), db: AsyncSession = Depends(get_db)
):
    """This user's past conversations with this agent, newest-active first,
    so the frontend can offer a "resume a past chat" list. `preview` is the
    last message's content, truncated -- just enough to recognize the thread,
    never the full transcript (that requires actually resuming it)."""
    rows = list(
        await db.scalars(
            select(Conversation)
            .where(Conversation.agent_id == agent_id, Conversation.user_id == user.id)
            .order_by(Conversation.updated_at.desc())
            .limit(50)
        )
    )
    summaries = []
    for row in rows:
        last = row.messages[-1] if row.messages else {}
        content = last.get("content") if isinstance(last, dict) else None
        preview = (content or "(no messages yet)")[:120]
        summaries.append(
            ConversationSummary(id=row.id, updated_at=row.updated_at.isoformat(), preview=preview)
        )
    return summaries


@router.get("/conversations/{conversation_id}", response_model=ConversationDetail)
async def get_conversation(
    conversation_id: str, user: User = Depends(current_user), db: AsyncSession = Depends(get_db)
):
    """Full message history for one persisted conversation, so the frontend
    can actually resume it (list_conversations above only returns a preview)."""
    conversation = await db.get(Conversation, conversation_id)
    if conversation is None or conversation.user_id != user.id:
        raise NotFoundError(f"conversation {conversation_id} not found", conversation_id=conversation_id)
    return ConversationDetail(
        id=conversation.id,
        agent_id=conversation.agent_id,
        messages=conversation.messages,
        updated_at=conversation.updated_at.isoformat(),
    )


@router.delete("/conversations/{conversation_id}")
async def delete_conversation(
    conversation_id: str, user: User = Depends(current_user), db: AsyncSession = Depends(get_db)
):
    conversation = await db.get(Conversation, conversation_id)
    if conversation is None or conversation.user_id != user.id:
        raise NotFoundError(f"conversation {conversation_id} not found", conversation_id=conversation_id)
    await db.delete(conversation)
    await db.flush()
    return {"deleted": True, "conversation_id": conversation_id}
