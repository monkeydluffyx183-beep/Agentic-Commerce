"""Real MCP protocol test (prompt.md s62: "Follow the actual MCP protocol and
schemas," and s60's optional external-agent demo: "the external agent should
connect to our MCP endpoint").

Uses the OFFICIAL `mcp` client SDK (mcp.client.session.ClientSession +
mcp.client.streamable_http.streamable_http_client) against our real
mcp.server.build_mcp_server() / create_mcp_asgi_app() ASGI app -- the exact
streamable-HTTP transport a real external MCP client (Claude Desktop, etc.)
would use. The only test-only substitution is the network layer: an
httpx2.ASGITransport calls the ASGI app in-process instead of over a real
socket, so this runs without binding a port -- everything above that (JSON-RPC
framing, the MCP handshake, tools/list, tools/call, our bearer-token
authorization inside tools/call) is the genuine protocol path.

Two things distinguish this from tests/unit/test_mcp_tools_dispatch.py (which
calls execute_tool directly): (1) it proves the low-level Server's
on_call_tool/on_list_tools registration actually matches TOOL_SPECS on the
wire, and (2) mcp/server.py's on_call_tool opens its OWN database session per
call via db.base.get_session_factory() -- a separate connection from this
test's `db_session` fixture -- so identity used here must be committed to the
real database, not left inside db_session's rolled-back transaction. Likewise
mcp/server.py builds its own Shopify client via shopify.factory.build_shopify_client
(the process-wide demo catalog singleton when Shopify is unconfigured, which
it is in this test environment) rather than accepting an injected fake -- so
catalog assertions here read from that real demo catalog, not from
tests/fakes.FakeShopifyClient.
"""
from __future__ import annotations

import contextlib
import json
import uuid
from decimal import Decimal

import httpx2
import mcp_types as types
import pytest
import pytest_asyncio
from agent_commerce.core.types import AgentGrantStatus, RequestContext, Scope
from agent_commerce.db.base import get_session_factory
from agent_commerce.db.models import (
    Agent,
    AgentGrant,
    AgentSession,
    Merchant,
    Policy,
    Product,
    ProductVariant,
    User,
)
from agent_commerce.identity.grants import _hash_token, generate_session_token
from agent_commerce.mcp.server import build_mcp_server, create_mcp_asgi_app
from mcp.client.session import ClientSession
from mcp.client.streamable_http import streamable_http_client
from sqlalchemy import delete, select


@pytest_asyncio.fixture
async def committed_identity():
    """mcp/server.py's on_call_tool resolves identity through its own DB
    session (db.base.get_session_factory()), a separate connection from the
    `db_session` fixture's rolled-back transaction -- so the identity chain
    here is committed for real, then torn down afterward."""
    factory = get_session_factory()
    async with factory() as session:
        user = User(email=f"mcp-proto-{uuid.uuid4().hex[:8]}@example.com")
        session.add(user)
        await session.flush()
        merchant = Merchant(owner_user_id=user.id, name="MCP Protocol Test Store", status="active")
        session.add(merchant)
        await session.flush()
        policy = Policy(
            user_id=user.id, version=1, is_active=True,
            max_transaction_amount=Decimal("5000"), daily_spend_limit=Decimal("15000"),
            approval_threshold=Decimal("2000"), allowed_categories=[], blocked_categories=[],
        )
        session.add(policy)
        agent = Agent(user_id=user.id, name="MCP Protocol Test Agent")
        session.add(agent)
        await session.flush()
        grant = AgentGrant(
            user_id=user.id, agent_id=agent.id, merchant_id=merchant.id,
            scopes=[s.value for s in Scope], status=AgentGrantStatus.ACTIVE,
        )
        session.add(grant)
        await session.flush()
        token = generate_session_token()
        agent_session = AgentSession(agent_grant_id=grant.id, token_hash=_hash_token(token))
        session.add(agent_session)
        await session.flush()
        await session.commit()

        ctx = RequestContext(
            user_id=user.id, agent_id=agent.id, merchant_id=merchant.id, agent_grant_id=grant.id,
            scopes=frozenset(Scope), session_id=agent_session.id, request_id=f"mcp-proto-{uuid.uuid4().hex[:8]}",
        )
        user_id = user.id

    yield ctx, token

    async with factory() as session:
        # search_catalog syncs Product/ProductVariant rows against this
        # merchant_id (NOT NULL FK) as a side effect of the test -- delete
        # those children before the merchant row itself, or the FK violates.
        product_ids = list(
            await session.scalars(select(Product.id).where(Product.merchant_id == merchant.id))
        )
        if product_ids:
            await session.execute(delete(ProductVariant).where(ProductVariant.product_id.in_(product_ids)))
            await session.execute(delete(Product).where(Product.id.in_(product_ids)))

        for model, id_value in [
            (AgentSession, agent_session.id), (AgentGrant, grant.id), (Agent, agent.id),
            (Policy, policy.id), (Merchant, merchant.id), (User, user_id),
        ]:
            row = await session.get(model, id_value)
            if row is not None:
                await session.delete(row)
        await session.commit()


@contextlib.asynccontextmanager
async def _connected_mcp_session(bearer_token: str):
    """Runs the real MCP server's session manager lifespan, connects a real
    ClientSession over an in-process ASGI transport, and performs the real
    MCP `initialize` handshake -- then yields a ready-to-use ClientSession."""
    server = build_mcp_server()
    app = create_mcp_asgi_app(server, path="/mcp")

    async with server.session_manager.run():
        transport = httpx2.ASGITransport(app=app)
        http_client = httpx2.AsyncClient(
            transport=transport,
            base_url="http://localhost:8000",
            headers={"Authorization": f"Bearer {bearer_token}"},
        )
        async with http_client:
            async with streamable_http_client(
                "http://localhost:8000/mcp", http_client=http_client
            ) as (read_stream, write_stream):
                async with ClientSession(read_stream, write_stream) as session:
                    await session.initialize()
                    yield session


@pytest.mark.asyncio
async def test_real_mcp_handshake_and_list_tools(committed_identity):
    """A real MCP client can initialize a session against our server and
    receive the real tool list -- not a hand-built dict, the actual
    tools/list response the low-level Server produces from TOOL_SPECS."""
    ctx, token = committed_identity

    async with _connected_mcp_session(token) as session:
        result = await session.list_tools()
        assert isinstance(result, types.ListToolsResult)
        tool_names = {t.name for t in result.tools}
        # Spot-check the first vertical slice's tools are present with real
        # JSON schemas (prompt.md s67), not the full first-and-later set --
        # create_return/cancel_order/update_shipping_address must NOT appear.
        assert {"search_catalog", "get_product", "create_cart", "create_checkout", "complete_checkout"} <= tool_names
        assert "create_return" not in tool_names
        assert "cancel_order" not in tool_names

        search_tool = next(t for t in result.tools if t.name == "search_catalog")
        assert search_tool.input_schema.get("type") == "object"
        assert "properties" in search_tool.input_schema


@pytest.mark.asyncio
async def test_real_mcp_tool_call_search_catalog_returns_real_catalog_data(committed_identity):
    """A real tools/call round-trip against the real demo catalog (Shopify is
    unconfigured in this test environment, so mcp/server.py's on_call_tool
    resolves shopify.factory.build_shopify_client to the process-wide
    DemoShopifyClient singleton -- the same one every real MCP client hitting
    this server would see). Confirms a specific product returned by an
    unfiltered search is then individually retrievable by name and by
    get_product, proving the wire response is real, structured, dynamically
    generated data (prompt.md s58) -- not an invented/hardcoded value."""
    ctx, token = committed_identity

    async with _connected_mcp_session(token) as session:
        result = await session.call_tool("search_catalog", {"limit": 5})
        assert result.is_error is False
        payload = json.loads(result.content[0].text)
        products = payload["products"]
        assert len(products) > 0

        target = products[0]
        title_fragment = target["title"].split(" ")[0]

        narrowed = await session.call_tool("search_catalog", {"query": title_fragment, "limit": 20})
        assert narrowed.is_error is False
        narrowed_payload = json.loads(narrowed.content[0].text)
        narrowed_titles = {p["title"] for p in narrowed_payload["products"]}
        assert target["title"] in narrowed_titles

        get_result = await session.call_tool("get_product", {"product_id": target["product_id"]})
        assert get_result.is_error is False
        get_payload = json.loads(get_result.content[0].text)
        assert get_payload["title"] == target["title"]


@pytest.mark.asyncio
async def test_real_mcp_tool_call_with_invalid_arguments_is_error_not_crash(committed_identity):
    """An extra/unexpected field (security.validation's extra="forbid") must
    surface as CallToolResult.is_error=True over the real wire protocol, not
    as an uncaught server error -- proving the allowlist enforcement
    (prompt.md s33) holds at the actual MCP transport boundary, not just in
    the bare execute_tool function."""
    ctx, token = committed_identity

    async with _connected_mcp_session(token) as session:
        result = await session.call_tool(
            "search_catalog", {"query": "hoodie", "raw_graphql": "{ shop { name } }"}
        )
        assert result.is_error is True


@pytest.mark.asyncio
async def test_real_mcp_unknown_tool_rejected(committed_identity):
    """The MCP tool allowlist (prompt.md s33): a tool name outside the
    registry must be rejected over the real protocol, not silently no-op."""
    ctx, token = committed_identity

    async with _connected_mcp_session(token) as session:
        result = await session.call_tool("execute_raw_sql", {"query": "DROP TABLE users;"})
        assert result.is_error is True


@pytest.mark.asyncio
async def test_real_mcp_missing_bearer_token_rejected():
    """Every tools/call must resolve identity from a bearer token
    (prompt.md s16/s34) -- no token at all must fail, not fall back to some
    default/global identity."""
    server = build_mcp_server()
    app = create_mcp_asgi_app(server, path="/mcp")

    async with server.session_manager.run():
        transport = httpx2.ASGITransport(app=app)
        http_client = httpx2.AsyncClient(transport=transport, base_url="http://localhost:8000")
        async with http_client:
            async with streamable_http_client(
                "http://localhost:8000/mcp", http_client=http_client
            ) as (read_stream, write_stream):
                async with ClientSession(read_stream, write_stream) as session:
                    await session.initialize()
                    result = await session.call_tool("search_catalog", {"query": "anything"})
                    assert result.is_error is True


@pytest.mark.asyncio
async def test_real_mcp_read_resource(committed_identity):
    """Read-only MCP resources (prompt.md s35) are reachable over the real
    protocol and enforce the same identity resolution as tools."""
    ctx, token = committed_identity

    async with _connected_mcp_session(token) as session:
        templates_result = await session.list_resource_templates()
        uri_templates = {t.uri_template for t in templates_result.resource_templates}
        assert "merchant://policies" in uri_templates

        read_result = await session.read_resource("merchant://policies")
        assert len(read_result.contents) == 1
        payload = json.loads(read_result.contents[0].text)
        assert "policy_version" in payload
        assert "max_transaction_amount" in payload
