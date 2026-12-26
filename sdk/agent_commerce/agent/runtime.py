"""Bounded Ollama tool-calling agent loop (prompt.md s23/s24).

Implements exactly the loop prompt.md s24 draws:

    USER -> QWEN -> TOOL CALL -> VALIDATE -> TOOL RESULT -> QWEN -> ... -> FINAL RESPONSE

`config.max_agent_steps` (default 10, MAX_AGENT_STEPS env var) bounds the
number of *round trips to Ollama* -- i.e. how many times this function calls
`/api/chat` -- since that is the resource an infinite loop would actually
exhaust (network latency, inference cost, real wall-clock time). If a single
Ollama response requests more than one tool_call (qwen2.5:7b rarely does, but
the wire format allows it), every one of those tool calls is executed within
that same round trip's budget slot -- each still gets its OWN `AgentStepLog`
entry (the dataclass has a single `tool_name` field, so one entry cannot
represent two calls at once), it just does not consume an additional round
trip from the budget.

Every logged event -- a tool call attempted (success or failure) or the final
natural-language response -- becomes exactly one `AgentStepLog`, appended in
order, satisfying prompt.md s24's "every step is logged" requirement. Nothing
is ever dropped from this trail, including denied/failed tool calls.

When the round-trip budget is exhausted without the model producing a final
(tool-call-free) response, this function returns an `AgentTurnResult` with
`stopped_reason="max_steps_exceeded"` rather than raising
`AgentStepLimitExceededError` -- a chat-facing caller (REST/websocket handler)
can then show the user whatever was learned so far instead of losing the
whole turn to an exception. `AgentStepLimitExceededError` (core/errors.py)
remains available for callers that prefer to raise on this condition; this
function never raises it itself. The same applies to an Ollama HTTP failure:
it ends the turn with `stopped_reason="error"` and a logged step carrying the
failure, rather than propagating the exception -- one infrastructure hiccup
should not crash whatever is driving this loop (a chat endpoint, a websocket).

The ONLY path from here to any commerce/payment action is
`agent.tools.run_tool_call` -> `mcp.tools.execute_tool` -- this module never
imports commerce/*, razorpay/*, or shopify/* directly, and never constructs a
RequestContext, ShopifyPort, or RazorpayPort itself (the caller passes all
three in, e.g. api/app routes via shopify/factory.py + razorpay/factory.py).
"""
from __future__ import annotations

import time
from collections.abc import Sequence
from typing import Any

import httpx
from sqlalchemy.ext.asyncio import AsyncSession

from agent_commerce.agent.planner import extract_tool_calls, final_response_text, is_final_response
from agent_commerce.agent.prompts import build_system_message
from agent_commerce.agent.tools import run_tool_call
from agent_commerce.agent.types import AgentStepLog, AgentTurnResult, ConversationState
from agent_commerce.config import AppConfig
from agent_commerce.core.errors import ConfigurationError
from agent_commerce.core.ports import RazorpayPort, ShopifyPort
from agent_commerce.core.types import RequestContext
from agent_commerce.mcp.schemas import ollama_tool_definitions

# qwen2.5:7b on typical hackathon-grade hardware takes ~10-15s per completion
# once the model is loaded, and considerably longer on a cold load. A single
# step can involve either, so give each round trip a generous ceiling rather
# than tuning it per-machine -- up to config.max_agent_steps of these may
# happen in one turn.
_OLLAMA_REQUEST_TIMEOUT = httpx.Timeout(120.0, connect=10.0)


def _filtered_tools(tool_names: "Sequence[str] | None") -> list[dict[str, Any]]:
    tools = ollama_tool_definitions()
    if tool_names is not None:
        allowed = set(tool_names)
        tools = [t for t in tools if t["function"]["name"] in allowed]
    return tools


async def _call_ollama(
    client: httpx.AsyncClient,
    *,
    base_url: str,
    model: str,
    messages: list[dict[str, Any]],
    tool_names: "Sequence[str] | None" = None,
) -> dict[str, Any]:
    response = await client.post(
        f"{base_url}/api/chat",
        json={"model": model, "messages": messages, "tools": _filtered_tools(tool_names), "stream": False},
        timeout=_OLLAMA_REQUEST_TIMEOUT,
    )
    response.raise_for_status()
    return response.json()


async def _call_groq(
    client: httpx.AsyncClient,
    *,
    base_url: str,
    api_key: str,
    model: str,
    messages: list[dict[str, Any]],
    tool_names: "Sequence[str] | None" = None,
) -> dict[str, Any]:
    """Groq's API is OpenAI-shaped: the response wraps the assistant message
    in `choices[0].message` rather than Ollama's bare top-level `message`.
    Unwrapping it into the same `{"message": ...}` shape here means the rest
    of run_agent_turn's loop (which reads `data.get("message")`) needs no
    provider-specific branching beyond this function and _call_ollama."""
    response = await client.post(
        f"{base_url}/chat/completions",
        json={"model": model, "messages": messages, "tools": _filtered_tools(tool_names), "stream": False},
        headers={"Authorization": f"Bearer {api_key}"},
        timeout=_OLLAMA_REQUEST_TIMEOUT,
    )
    response.raise_for_status()
    data = response.json()
    choices = data.get("choices") or []
    message = choices[0].get("message") if choices else {}
    return {"message": message or {}}


async def run_agent_turn(
    session: AsyncSession,
    *,
    shopify: ShopifyPort,
    razorpay: RazorpayPort,
    config: AppConfig,
    ctx: RequestContext,
    conversation: ConversationState,
    user_message: str,
    tool_names: "Sequence[str] | None" = None,
    system_message: dict[str, Any] | None = None,
    provider: str = "ollama",
    model_override: str | None = None,
) -> AgentTurnResult:
    """Runs one user turn through the bounded LLM <-> tool loop.

    `conversation` is mutated in place (system + user + assistant + tool
    messages appended in OpenAI/Ollama wire format) and also returned inside
    the AgentTurnResult's caller-visible side effect -- the caller owns
    persisting it between turns, this function owns none of that storage.

    `tool_names`/`system_message` let a caller run a different agent persona
    (e.g. the merchant-companion agent, see agent/prompts.py) through this
    exact same bounded loop -- both default to the original shopper behavior
    (every registered tool, SYSTEM_PROMPT) when omitted. Note this is a UX/
    latency optimization only, not the security boundary: mcp.tools.execute_tool
    still checks the caller's actual RequestContext.scopes on every call
    regardless of which tools were offered to the model.

    `provider`/`model_override` let the caller pick "ollama" (default) or
    "groq" per request, e.g. from a frontend dropdown -- see
    api/app/routes/chat.py. Raises ConfigurationError immediately (before any
    HTTP call) if "groq" is requested but GROQ_API_KEY/GROQ_MODEL are not
    set, the same "fail loudly, never fake it" discipline razorpay/factory.py
    uses for an unconfigured Razorpay.
    """
    if provider == "groq" and not config.groq.is_configured:
        raise ConfigurationError(
            "Groq is not configured -- set GROQ_API_KEY and GROQ_MODEL to use it as a chat provider",
            provider="groq",
        )
    if provider not in {"ollama", "groq"}:
        raise ConfigurationError(f"unknown chat provider {provider!r}", provider=provider)

    if not conversation.messages:
        conversation.messages.append(system_message or build_system_message())
    conversation.messages.append({"role": "user", "content": user_message})

    steps: list[AgentStepLog] = []
    step_number = 0
    max_steps = config.max_agent_steps

    async with httpx.AsyncClient() as client:
        for _round_trip in range(max_steps):
            start = time.monotonic()
            try:
                if provider == "groq":
                    data = await _call_groq(
                        client,
                        base_url=config.groq.base_url,
                        api_key=config.groq.api_key,
                        model=model_override or config.groq.model,
                        messages=conversation.messages,
                        tool_names=tool_names,
                    )
                else:
                    data = await _call_ollama(
                        client,
                        base_url=config.ollama.base_url,
                        model=model_override or config.ollama.model,
                        messages=conversation.messages,
                        tool_names=tool_names,
                    )
            except httpx.HTTPError as exc:
                duration_ms = (time.monotonic() - start) * 1000
                step_number += 1
                steps.append(
                    AgentStepLog(
                        step_number=step_number,
                        tool_name=None,
                        tool_input=None,
                        tool_output=None,
                        error=f"{provider}_request_failed: {exc}",
                        duration_ms=duration_ms,
                    )
                )
                return AgentTurnResult(
                    final_response=(
                        "I couldn't reach the language model to process your request. "
                        "Please try again shortly."
                    ),
                    steps=tuple(steps),
                    stopped_reason="error",
                )
            duration_ms = (time.monotonic() - start) * 1000

            assistant_message = data.get("message") or {}
            conversation.messages.append(assistant_message)

            if is_final_response(assistant_message):
                step_number += 1
                steps.append(
                    AgentStepLog(
                        step_number=step_number,
                        tool_name=None,
                        tool_input=None,
                        tool_output=None,
                        error=None,
                        duration_ms=duration_ms,
                    )
                )
                return AgentTurnResult(
                    final_response=final_response_text(assistant_message),
                    steps=tuple(steps),
                    stopped_reason="final_response",
                )

            for raw_tool_call in extract_tool_calls(assistant_message):
                outcome = await run_tool_call(
                    session,
                    shopify=shopify,
                    razorpay=razorpay,
                    config=config,
                    ctx=ctx,
                    raw_tool_call=raw_tool_call,
                )
                step_number += 1
                steps.append(
                    AgentStepLog(
                        step_number=step_number,
                        tool_name=outcome.tool_name,
                        tool_input=outcome.tool_input,
                        tool_output=outcome.tool_output,
                        error=outcome.error,
                        duration_ms=outcome.duration_ms,
                    )
                )
                conversation.messages.append(outcome.to_ollama_message())

    return AgentTurnResult(
        final_response=(
            "I reached the maximum number of steps allowed for this request without finishing. "
            "Please try rephrasing or breaking your request into smaller steps."
        ),
        steps=tuple(steps),
        stopped_reason="max_steps_exceeded",
    )
