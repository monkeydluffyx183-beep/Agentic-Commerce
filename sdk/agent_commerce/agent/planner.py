"""Continue/stop decision for the bounded agent loop (prompt.md s24).

Single responsibility: given the latest Ollama `/api/chat` response message,
decide whether the loop should keep going (there are tool_calls to execute)
or stop (the assistant produced a final answer with no further tool calls).
agent/runtime.py owns the HTTP call and the tool-dispatch/step-bookkeeping;
this module owns only the "are we done yet" read of a message, so that
decision is isolated and testable instead of buried inside runtime.py's loop
body.
"""
from __future__ import annotations

from typing import Any


def extract_tool_calls(assistant_message: dict[str, Any]) -> list[dict[str, Any]]:
    """Returns the assistant message's `tool_calls` list, or [] if absent,
    None, or malformed. Ollama omits the key entirely on a final text answer."""
    tool_calls = assistant_message.get("tool_calls")
    if not isinstance(tool_calls, list):
        return []
    return tool_calls


def is_final_response(assistant_message: dict[str, Any]) -> bool:
    """True when the assistant's message carries no tool_calls, i.e. it is a
    (possibly empty) final natural-language answer rather than another tool
    request. The loop must always terminate on this signal -- there is no
    other stopping condition for a well-behaved model turn."""
    return len(extract_tool_calls(assistant_message)) == 0


def final_response_text(assistant_message: dict[str, Any]) -> str:
    """The user-facing text for a final response. Falls back to a neutral
    message when the model returned empty/missing content, so callers never
    surface an empty string as "the answer"."""
    content = assistant_message.get("content")
    if isinstance(content, str) and content.strip():
        return content
    return "I wasn't able to produce a response for that request."
