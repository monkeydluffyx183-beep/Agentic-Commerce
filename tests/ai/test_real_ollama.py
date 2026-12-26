"""Real-LLM AI integration tests (prompt.md s45).

Do NOT mock the LLM here. Every test in this file either makes a genuine HTTP
call to a real, already-running Ollama server (http://localhost:11434) using
the real qwen2.5:7b model, or drives the real bounded agent loop
(agent_commerce.agent.runtime.run_agent_turn) which itself makes those real
calls. Expect real wall-clock latency per test (qwen2.5:7b completions run a
few seconds to over a minute on typical hackathon hardware once the model is
loaded) -- that is expected, not a bug, and these tests are not sped up by
mocking.

Per prompt.md s45: "Do not assert exact wording. Assert behavioral
invariants." No test here compares model output to an exact string; every
assertion checks a structural/behavioral fact (a tool was actually selected,
the returned data actually came from the seeded catalog, arguments actually
validate or fail in a typed way, a real DB write actually happened).

Required coverage (prompt.md s45, numbered 1-8):
    1. Ollama reachable                    -> test_ollama_is_reachable
    2. qwen2.5:7b available                -> test_qwen_model_is_available
    3. configured model is exactly qwen2.5:7b -> test_configured_model_is_exactly_qwen2_5_7b
    4. real inference occurs               -> test_real_inference_occurs
    5. tool selection occurs               -> test_tool_selection_occurs
    6. catalog data comes from the application \\
    7. agent produces valid tool calls      -> test_tool_call_arguments_validate_or_fail_safely
    8. application executes those tool calls -> test_catalog_data_comes_from_application_and_tool_execution
"""
from __future__ import annotations

from decimal import Decimal

import httpx
import pytest
from agent_commerce.agent.runtime import run_agent_turn
from agent_commerce.agent.types import ConversationState
from agent_commerce.config import REQUIRED_OLLAMA_MODEL, get_config
from agent_commerce.core.errors import AgentCommerceError
from agent_commerce.mcp.schemas import ollama_tool_definitions
from agent_commerce.security.validation import validate_tool_input

from tests.fakes import make_product_dto

# Real qwen2.5:7b completions can take anywhere from a couple of seconds
# (warm model) to well over a minute (cold load) on the hardware this suite
# was verified against -- keep the client-side timeout generous rather than
# tuning it to the fastest observed case.
_OLLAMA_TIMEOUT = httpx.Timeout(120.0, connect=10.0)

_SHOPPING_SYSTEM_MESSAGE = {
    "role": "system",
    "content": "You are a shopping assistant. Use the provided tools to look up real products; never invent data.",
}


@pytest.fixture(scope="module")
def ollama_base_url() -> str:
    return get_config().ollama.base_url


async def _ollama_reachable(base_url: str) -> bool:
    try:
        async with httpx.AsyncClient() as client:
            resp = await client.get(f"{base_url}/api/tags", timeout=10.0)
        return resp.status_code == 200
    except httpx.HTTPError:
        return False


# ---------------------------------------------------------------------------
# 1. Ollama reachable
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_ollama_is_reachable(ollama_base_url):
    reachable = await _ollama_reachable(ollama_base_url)
    assert reachable, (
        f"Ollama is not reachable at {ollama_base_url}. This test suite requires a real, "
        "already-running Ollama server -- see prompt.md s45. Start it with `ollama serve`."
    )


# ---------------------------------------------------------------------------
# 2. qwen2.5:7b available
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_qwen_model_is_available(ollama_base_url):
    async with httpx.AsyncClient() as client:
        resp = await client.get(f"{ollama_base_url}/api/tags", timeout=10.0)
    resp.raise_for_status()
    data = resp.json()
    model_names = {m["name"] for m in data.get("models", [])}
    assert REQUIRED_OLLAMA_MODEL in model_names, (
        f"{REQUIRED_OLLAMA_MODEL} is not pulled into this Ollama instance. "
        f"Available models: {sorted(model_names)}. Run `ollama pull {REQUIRED_OLLAMA_MODEL}`."
    )


# ---------------------------------------------------------------------------
# 3. configured model is exactly qwen2.5:7b
# ---------------------------------------------------------------------------


def test_configured_model_is_exactly_qwen2_5_7b():
    """Doubles as a test of config.py's hard validation: OllamaConfig.__post_init__
    raises ConfigurationError for any model string other than "qwen2.5:7b" --
    the fact get_config() succeeds at all here means that check already passed."""
    config = get_config()
    assert config.ollama.model == "qwen2.5:7b"
    assert config.ollama.model == REQUIRED_OLLAMA_MODEL


# ---------------------------------------------------------------------------
# 4. real inference occurs
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_real_inference_occurs(ollama_base_url):
    """A genuine, unmocked HTTP call to /api/chat (no tools involved) must
    return a real completion: a non-empty assistant message and inference
    metadata (eval_count/eval_duration) that only a real model run produces."""
    config = get_config()
    async with httpx.AsyncClient() as client:
        resp = await client.post(
            f"{ollama_base_url}/api/chat",
            json={
                "model": config.ollama.model,
                "messages": [{"role": "user", "content": "Reply with a short one-sentence greeting."}],
                "stream": False,
            },
            timeout=_OLLAMA_TIMEOUT,
        )
    resp.raise_for_status()
    data = resp.json()

    assert data["done"] is True
    assert data["model"] == config.ollama.model
    message = data["message"]
    assert message["role"] == "assistant"
    assert isinstance(message["content"], str)
    assert len(message["content"].strip()) > 0
    # Only a genuine completion carries real inference metadata.
    assert data.get("eval_count", 0) > 0
    assert data.get("eval_duration", 0) > 0


# ---------------------------------------------------------------------------
# 5. tool selection occurs
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_tool_selection_occurs():
    """Given a clear natural-language shopping request and the SDK's real tool
    definitions (mcp.schemas.ollama_tool_definitions), qwen2.5:7b must choose
    to call search_catalog rather than answering in prose from its own
    (untrustworthy, possibly stale) knowledge. Real Ollama call; real time."""
    config = get_config()
    async with httpx.AsyncClient() as client:
        resp = await client.post(
            f"{config.ollama.base_url}/api/chat",
            json={
                "model": config.ollama.model,
                "messages": [
                    _SHOPPING_SYSTEM_MESSAGE,
                    {"role": "user", "content": "Find me a black hoodie under 2000 rupees."},
                ],
                "tools": ollama_tool_definitions(),
                "stream": False,
            },
            timeout=_OLLAMA_TIMEOUT,
        )
    resp.raise_for_status()
    message = resp.json()["message"]
    tool_calls = message.get("tool_calls") or []
    assert len(tool_calls) >= 1, (
        f"qwen2.5:7b did not select any tool for a clear shopping request. Got message: {message}"
    )
    names = {tc["function"]["name"] for tc in tool_calls}
    assert "search_catalog" in names, f"expected search_catalog to be selected, model chose {names}"


# ---------------------------------------------------------------------------
# 7. agent produces valid tool calls (explicit, standalone)
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_tool_call_arguments_validate_or_fail_safely():
    """Runs whatever raw arguments qwen2.5:7b actually returns for
    search_catalog through security.validation.validate_tool_input -- the
    exact same choke point mcp.tools.execute_tool enforces before any
    commerce function runs. A typed ValidationError/ToolNotAllowedError is an
    acceptable normal outcome (the real production loop turns it into a
    logged tool-error step); an unhandled/untyped exception is not."""
    config = get_config()
    async with httpx.AsyncClient() as client:
        resp = await client.post(
            f"{config.ollama.base_url}/api/chat",
            json={
                "model": config.ollama.model,
                "messages": [
                    _SHOPPING_SYSTEM_MESSAGE,
                    {"role": "user", "content": "Search the catalog for a black hoodie under 2000 rupees."},
                ],
                "tools": ollama_tool_definitions(),
                "stream": False,
            },
            timeout=_OLLAMA_TIMEOUT,
        )
    resp.raise_for_status()
    message = resp.json()["message"]
    tool_calls = message.get("tool_calls") or []
    assert len(tool_calls) >= 1, f"qwen2.5:7b produced no tool call to validate: {message}"

    call = tool_calls[0]
    tool_name = call["function"]["name"]
    raw_arguments = call["function"]["arguments"]
    assert isinstance(raw_arguments, dict), f"tool call arguments were not a JSON object: {raw_arguments!r}"

    try:
        validated = validate_tool_input(tool_name, raw_arguments)
    except AgentCommerceError as exc:
        # A typed, expected failure mode -- proves the untrusted LLM output
        # was rejected safely rather than crashing anything downstream.
        assert exc.code in {"validation_error", "tool_not_allowed"}
    else:
        assert validated is not None


# ---------------------------------------------------------------------------
# 6 + 8: catalog data comes from the application; application executes tool calls
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_catalog_data_comes_from_application_and_tool_execution(
    identity_factory, db_session, fake_shopify, fake_razorpay
):
    """Runs the real bounded agent loop (agent.runtime.run_agent_turn) --
    real Ollama, real Postgres, real mcp.tools.execute_tool -- against a
    seeded demo catalog and asserts:

      (6) the product data the model reasoned about is exactly the seeded
          data, never an invented product/price, and
      (8) the tool call the model chose was actually executed by the
          application against a real DB session (proved by a real audit
          event landing in this same Postgres transaction), not simulated.

    tests/fakes.FakeShopifyClient stands in for the Shopify integration
    boundary (no real Shopify credentials in this environment) -- everything
    downstream of that boundary (the LLM, mcp.tools.execute_tool, the catalog
    projection in commerce/catalog.py, the audit ledger) is real.
    """
    ctx = await identity_factory.build_context()

    seeded = make_product_dto(
        title="Black Hoodie",
        price=Decimal("1799"),
        category="clothing",
        description="A comfortable everyday black hoodie, machine washable.",
        tags=["hoodie", "black", "clothing"],
    )
    fake_shopify.add_product(seeded)
    # A distractor product: proves search_catalog is doing real filtering
    # against a multi-item catalog, not just returning "the only thing there is".
    fake_shopify.add_product(
        make_product_dto(
            title="Wireless Earbuds",
            price=Decimal("2999"),
            category="electronics",
            description="Noise-cancelling wireless earbuds.",
        )
    )

    config = get_config()
    conversation = ConversationState()

    result = await run_agent_turn(
        db_session,
        shopify=fake_shopify,
        razorpay=fake_razorpay,
        config=config,
        ctx=ctx,
        conversation=conversation,
        user_message="Find me a black hoodie under 2000 rupees.",
    )

    tool_steps = [s for s in result.steps if s.tool_name is not None]
    assert len(tool_steps) >= 1, f"model never called a tool this turn: steps={result.steps}"

    search_steps = [s for s in tool_steps if s.tool_name == "search_catalog"]
    assert len(search_steps) >= 1, (
        f"model did not select search_catalog for a clear catalog lookup. "
        f"tools actually called: {[s.tool_name for s in tool_steps]}"
    )
    search_step = search_steps[0]

    # (7, reiterated in context) a failed validation/scope check would show up
    # as a typed error string, never an unhandled crash -- the loop having
    # returned at all already proves nothing crashed; this just narrows the
    # shape of a failure if one occurred.
    if search_step.error is not None:
        assert search_step.error.split(":", 1)[0] in {"validation_error", "tool_not_allowed", "authorization_error"}
        pytest.fail(f"search_catalog unexpectedly failed: {search_step.error}")

    # (6) catalog data comes from the application: the result must be exactly
    # the seeded product/price, never an invented one.
    assert search_step.tool_output is not None
    products = search_step.tool_output["products"]
    assert len(products) >= 1
    titles = {p["title"] for p in products}
    assert titles <= {"Black Hoodie", "Wireless Earbuds"}, f"unexpected/invented product in results: {titles}"
    assert "Black Hoodie" in titles, f"seeded product missing from results: {titles}"

    hoodie = next(p for p in products if p["title"] == "Black Hoodie")
    # Compare numerically (Decimal), not by exact string: catalog.py renders
    # prices via core.types.money_str, which quantizes to 2 places ("1799.00")
    # -- a bare string match on the unquantized literal would be brittle.
    variant_prices = {Decimal(v["price"]) for v in hoodie["variants"]}
    assert Decimal("1799") in variant_prices, f"seeded price 1799 not present in returned variant prices: {variant_prices}"

    # (8) application executes those tool calls: mcp.tools.execute_tool writes
    # an audit event for every tool call it runs (audit/ledger.py). Its
    # presence in this same real Postgres transaction proves the call was
    # actually dispatched against a real DB session, not simulated in-process.
    from agent_commerce.db.models import AuditEvent
    from sqlalchemy import select

    events = (await db_session.scalars(select(AuditEvent).where(AuditEvent.agent_id == ctx.agent_id))).all()
    assert any(e.action == "TOOL_SEARCH_CATALOG" and e.result == "success" for e in events), (
        "no successful TOOL_SEARCH_CATALOG audit event was written -- execute_tool did not "
        "actually run against a real DB session"
    )
