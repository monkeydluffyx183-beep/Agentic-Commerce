"""Public contract for the Qwen2.5:7b agent runtime (agent/runtime.py).

Frozen so mcp/server.py, api/app routes, and tests can depend on this shape
without waiting on the runtime implementation. The runtime's only path to
commerce/payment actions is agent_commerce.mcp.tools.execute_tool -- the same
function the MCP transport server calls -- so business logic stays in one
place (prompt.md s61) regardless of whether the caller is our own chat UI or
an external MCP client.
"""
from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any


@dataclass(frozen=True, slots=True)
class AgentStepLog:
    """One iteration of the bounded agent loop (prompt.md s24). Logged
    unconditionally, including on tool failure/denial -- the loop never hides a
    failed tool call from the audit trail."""

    step_number: int
    tool_name: str | None
    tool_input: dict[str, Any] | None
    tool_output: dict[str, Any] | None
    error: str | None
    duration_ms: float


@dataclass(frozen=True, slots=True)
class AgentTurnResult:
    final_response: str
    steps: tuple[AgentStepLog, ...]
    stopped_reason: str  # "final_response" | "max_steps_exceeded" | "error"


@dataclass(slots=True)
class ConversationState:
    """Caller-owned chat history in OpenAI/Ollama message format:
    [{"role": "user"|"assistant"|"tool", "content": str, ...}]. The runtime
    appends to and returns this so a REST/websocket layer can persist it
    between turns without the runtime owning storage."""

    messages: list[dict[str, Any]] = field(default_factory=list)
