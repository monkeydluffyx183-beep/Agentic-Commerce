"""Pure unit tests for agent/planner.py (continue/stop decision) and
agent/tools.py:parse_tool_call (Ollama tool_call parsing). Both are pure,
no-DB, no-network functions, but were previously only exercised indirectly
through tests/ai/ and tests/e2e/, which require a real running Ollama server.
These tests run everywhere, including CI with no Ollama available.
"""
from __future__ import annotations

from agent_commerce.agent.planner import extract_tool_calls, final_response_text, is_final_response
from agent_commerce.agent.tools import parse_tool_call


def test_extract_tool_calls_returns_list_when_present():
    message = {"role": "assistant", "tool_calls": [{"id": "call_1", "function": {"name": "search_catalog", "arguments": {}}}]}
    calls = extract_tool_calls(message)
    assert len(calls) == 1
    assert calls[0]["function"]["name"] == "search_catalog"


def test_extract_tool_calls_returns_empty_list_when_absent():
    assert extract_tool_calls({"role": "assistant", "content": "Here is your answer."}) == []


def test_extract_tool_calls_returns_empty_list_when_malformed():
    assert extract_tool_calls({"role": "assistant", "tool_calls": "not-a-list"}) == []
    assert extract_tool_calls({"role": "assistant", "tool_calls": None}) == []


def test_is_final_response_true_with_no_tool_calls():
    assert is_final_response({"role": "assistant", "content": "Done."}) is True


def test_is_final_response_false_with_tool_calls():
    message = {"role": "assistant", "tool_calls": [{"id": "c1", "function": {"name": "get_cart", "arguments": {}}}]}
    assert is_final_response(message) is False


def test_final_response_text_returns_content_when_present():
    assert final_response_text({"role": "assistant", "content": "Here you go."}) == "Here you go."


def test_final_response_text_falls_back_on_empty_content():
    assert final_response_text({"role": "assistant", "content": ""}) != ""
    assert final_response_text({"role": "assistant", "content": "   "}) != ""


def test_final_response_text_falls_back_on_missing_content():
    assert final_response_text({"role": "assistant"}) != ""


def test_parse_tool_call_extracts_id_name_and_arguments():
    raw = {"id": "call_abc", "function": {"name": "search_catalog", "arguments": {"query": "hoodie"}}}
    tool_call_id, tool_name, raw_arguments = parse_tool_call(raw)
    assert tool_call_id == "call_abc"
    assert tool_name == "search_catalog"
    assert raw_arguments == {"query": "hoodie"}


def test_parse_tool_call_handles_missing_function_key():
    tool_call_id, tool_name, raw_arguments = parse_tool_call({"id": "call_x"})
    assert tool_call_id == "call_x"
    assert tool_name == ""
    assert raw_arguments == {}


def test_parse_tool_call_handles_missing_name():
    tool_call_id, tool_name, raw_arguments = parse_tool_call({"id": "call_y", "function": {"arguments": {}}})
    assert tool_name == ""


def test_parse_tool_call_handles_non_dict_arguments_without_crashing():
    raw = {"id": "call_z", "function": {"name": "get_cart", "arguments": "not-a-dict"}}
    tool_call_id, tool_name, raw_arguments = parse_tool_call(raw)
    assert tool_name == "get_cart"
    assert raw_arguments == {}


def test_parse_tool_call_handles_completely_malformed_input_without_crashing():
    tool_call_id, tool_name, raw_arguments = parse_tool_call({})
    assert tool_call_id is None
    assert tool_name == ""
    assert raw_arguments == {}
