"""Unit tests for agent/runtime.py's provider selection (Ollama vs Groq).

Uses httpx.MockTransport rather than a real network call so these run
everywhere, including CI with no Groq/Ollama credentials -- the same
no-network discipline as tests/unit/test_agent_planner.py.
"""
from __future__ import annotations

import json

import httpx
import pytest
from agent_commerce.agent.runtime import _call_groq, _call_ollama, run_agent_turn
from agent_commerce.agent.types import ConversationState
from agent_commerce.config import AppConfig, GroqConfig
from agent_commerce.core.errors import ConfigurationError


def _groq_response_transport(captured: dict) -> httpx.MockTransport:
    def handler(request: httpx.Request) -> httpx.Response:
        captured["url"] = str(request.url)
        captured["headers"] = dict(request.headers)
        captured["json"] = json.loads(request.content)
        return httpx.Response(
            200,
            json={
                "choices": [
                    {"message": {"role": "assistant", "content": "hello from groq"}}
                ]
            },
        )

    return httpx.MockTransport(handler)


@pytest.mark.asyncio
async def test_call_groq_sends_bearer_auth_and_unwraps_choices_message():
    captured: dict = {}
    async with httpx.AsyncClient(transport=_groq_response_transport(captured)) as client:
        data = await _call_groq(
            client,
            base_url="https://api.groq.com/openai/v1",
            api_key="test-groq-key",
            model="openai/gpt-oss-20b",
            messages=[{"role": "user", "content": "hi"}],
        )

    assert captured["url"] == "https://api.groq.com/openai/v1/chat/completions"
    assert captured["headers"]["authorization"] == "Bearer test-groq-key"
    assert captured["json"]["model"] == "openai/gpt-oss-20b"
    # Unwrapped into the same {"message": ...} shape _call_ollama returns, so
    # run_agent_turn's loop needs no provider branching beyond the call itself.
    assert data == {"message": {"role": "assistant", "content": "hello from groq"}}


@pytest.mark.asyncio
async def test_call_groq_handles_empty_choices_without_crashing():
    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(200, json={"choices": []})

    async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as client:
        data = await _call_groq(
            client,
            base_url="https://api.groq.com/openai/v1",
            api_key="k",
            model="m",
            messages=[],
        )
    assert data == {"message": {}}


@pytest.mark.asyncio
async def test_call_ollama_sends_native_shape_and_no_auth_header():
    captured: dict = {}

    def handler(request: httpx.Request) -> httpx.Response:
        captured["url"] = str(request.url)
        captured["has_auth"] = "authorization" in {k.lower() for k in request.headers}
        return httpx.Response(200, json={"message": {"role": "assistant", "content": "hi"}})

    async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as client:
        data = await _call_ollama(
            client, base_url="http://localhost:11434", model="qwen2.5:7b", messages=[]
        )

    assert captured["url"] == "http://localhost:11434/api/chat"
    assert captured["has_auth"] is False
    assert data == {"message": {"role": "assistant", "content": "hi"}}


@pytest.mark.asyncio
async def test_run_agent_turn_rejects_groq_when_unconfigured(identity_factory, db_session, fake_shopify, fake_razorpay):
    ctx = await identity_factory.build_context()
    config = AppConfig(groq=GroqConfig(api_key=None, model=None))
    with pytest.raises(ConfigurationError):
        await run_agent_turn(
            db_session,
            shopify=fake_shopify,
            razorpay=fake_razorpay,
            config=config,
            ctx=ctx,
            conversation=ConversationState(),
            user_message="hello",
            provider="groq",
        )


@pytest.mark.asyncio
async def test_run_agent_turn_rejects_unknown_provider(identity_factory, db_session, fake_shopify, fake_razorpay):
    ctx = await identity_factory.build_context()
    with pytest.raises(ConfigurationError):
        await run_agent_turn(
            db_session,
            shopify=fake_shopify,
            razorpay=fake_razorpay,
            config=AppConfig(),
            ctx=ctx,
            conversation=ConversationState(),
            user_message="hello",
            provider="anthropic",
        )
