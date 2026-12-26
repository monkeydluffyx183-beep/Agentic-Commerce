"""Adapter: one Ollama `tool_call` dict -> agent_commerce.mcp.tools.execute_tool
-> one Ollama `{"role": "tool", ...}` result message.

This is the ONLY file that imports mcp.tools.execute_tool from the agent
package and the ONLY file that formats an Ollama tool-result message --
agent/runtime.py stays free of both the dispatch call and the translation
logic, per this task's file-boundary requirement.

Every AgentCommerceError raised by execute_tool (ToolNotAllowedError,
ValidationError, ScopeError, ApprovalRequiredError, ApprovalInvalidatedError,
NotFoundError, PolicyDeniedError, ...) is caught here and turned into a
tool-result the model can see and react to (rephrase, ask the user, explain a
denial) -- a denied/invalid tool call is normal agentic behavior, not a crash.
execute_tool has already written its own audit event for the failure before
raising, so no additional audit call is needed here.
"""
from __future__ import annotations

import json
import time
from dataclasses import dataclass
from typing import Any

from sqlalchemy.ext.asyncio import AsyncSession

from agent_commerce.config import AppConfig
from agent_commerce.core.errors import AgentCommerceError
from agent_commerce.core.ports import RazorpayPort, ShopifyPort
from agent_commerce.core.types import RequestContext
from agent_commerce.mcp.tools import execute_tool


@dataclass(frozen=True, slots=True)
class ToolCallOutcome:
    """Result of executing one Ollama tool_call. `error` is set exactly when
    `tool_output` is None -- never both, never neither."""

    tool_call_id: str | None
    tool_name: str
    tool_input: dict[str, Any]
    tool_output: dict[str, Any] | None
    error: str | None
    duration_ms: float

    def to_ollama_message(self) -> dict[str, Any]:
        """The `{"role": "tool", ...}` message to append to the conversation
        and send back to Ollama on the next /api/chat call."""
        body: dict[str, Any] = self.tool_output if self.error is None else {"error": self.error}
        message: dict[str, Any] = {
            "role": "tool",
            "name": self.tool_name,
            "content": json.dumps(body, default=str),
        }
        if self.tool_call_id is not None:
            message["tool_call_id"] = self.tool_call_id
        return message


def parse_tool_call(raw_tool_call: dict[str, Any]) -> tuple[str | None, str, dict[str, Any]]:
    """Extracts (tool_call_id, tool_name, raw_arguments) from an Ollama
    tool_call dict shaped `{"id": ..., "function": {"name": ..., "arguments": {...}}}`.
    A malformed/missing name resolves to "" so the subsequent execute_tool call
    fails with ToolNotAllowedError (a normal, logged denial) instead of raising
    a KeyError deep inside the loop -- untrusted LLM output must never be able
    to crash the runtime by omitting an expected field."""
    tool_call_id = raw_tool_call.get("id")
    function = raw_tool_call.get("function")
    function = function if isinstance(function, dict) else {}
    tool_name = function.get("name") or ""
    raw_arguments = function.get("arguments")
    if not isinstance(raw_arguments, dict):
        raw_arguments = {}
    return tool_call_id, tool_name, raw_arguments


async def run_tool_call(
    session: AsyncSession,
    *,
    shopify: ShopifyPort,
    razorpay: RazorpayPort,
    config: AppConfig,
    ctx: RequestContext,
    raw_tool_call: dict[str, Any],
) -> ToolCallOutcome:
    """Executes one Ollama tool_call through the single choke point
    (mcp.tools.execute_tool) -- the same function the MCP transport server
    uses -- and never touches commerce/*, razorpay/*, or shopify/* directly.
    """
    tool_call_id, tool_name, raw_arguments = parse_tool_call(raw_tool_call)

    start = time.monotonic()
    try:
        result = await execute_tool(
            session,
            shopify=shopify,
            razorpay=razorpay,
            config=config,
            ctx=ctx,
            tool_name=tool_name,
            raw_arguments=raw_arguments,
        )
    except AgentCommerceError as exc:
        duration_ms = (time.monotonic() - start) * 1000
        return ToolCallOutcome(
            tool_call_id=tool_call_id,
            tool_name=tool_name,
            tool_input=raw_arguments,
            tool_output=None,
            error=f"{exc.code}: {exc.message}",
            duration_ms=duration_ms,
        )

    duration_ms = (time.monotonic() - start) * 1000
    return ToolCallOutcome(
        tool_call_id=tool_call_id,
        tool_name=tool_name,
        tool_input=raw_arguments,
        tool_output=result,
        error=None,
        duration_ms=duration_ms,
    )
