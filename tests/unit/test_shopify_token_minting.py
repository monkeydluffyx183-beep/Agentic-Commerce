"""Unit tests for shopify/tokens.py — runtime access-token minting.

Context: Shopify stopped issuing non-expiring `shpat_` tokens for custom apps
in January 2026. Every token the client-credentials grant returns lasts ~24h,
so a token pasted into SHOPIFY_ACCESS_TOKEN dies overnight -- observed as a
401 mid-session. The app therefore mints and refreshes its own.

Uses httpx.MockTransport so these run with no network and no credentials.
"""
from __future__ import annotations

import asyncio
import time

import httpx
import pytest
from agent_commerce.config import ShopifyConfig
from agent_commerce.core.errors import ShopifyAuthError
from agent_commerce.shopify import tokens as T


@pytest.fixture(autouse=True)
def _clear_cache():
    T.reset_token_cache()
    yield
    T.reset_token_cache()


def _cfg(**overrides) -> ShopifyConfig:
    base = {
        "shop_domain": "test-store.myshopify.com",
        "client_id": "cid-123",
        "client_secret": "shpss_secret",
        "access_token": None,
    }
    base.update(overrides)
    return ShopifyConfig(**base)


def _patch_client(monkeypatch, handler) -> None:
    """Route every httpx.AsyncClient through `handler`.

    tokens.py constructs its client as AsyncClient(timeout=...), so the
    replacement must drop any caller-supplied `transport` before injecting its
    own -- passing both raises "got multiple values for keyword argument".
    """
    # Capture the real class FIRST: after monkeypatching, `httpx.AsyncClient`
    # resolves to `factory` itself, so constructing via the module attribute
    # would recurse until the stack blew.
    real_client_cls = httpx.AsyncClient

    def factory(*args, **kwargs):
        kwargs.pop("transport", None)
        return real_client_cls(*args, transport=httpx.MockTransport(handler), **kwargs)

    monkeypatch.setattr(httpx, "AsyncClient", factory)


def _mint_handler(calls: list, *, token: str = "shpat_minted", expires_in: int = 86399):
    def handler(request: httpx.Request) -> httpx.Response:
        calls.append(request)
        return httpx.Response(
            200, json={"access_token": token, "scope": "read_products", "expires_in": expires_in}
        )

    return handler


@pytest.mark.asyncio
async def test_static_token_wins_and_never_mints(monkeypatch):
    """An explicitly configured token must be used verbatim -- that keeps an
    existing working setup unchanged and lets someone pin a token."""
    calls: list = []

    async def _should_not_run(config):  # pragma: no cover
        raise AssertionError("must not mint when a static token is configured")

    monkeypatch.setattr(T, "_mint", _should_not_run)
    token = await T.get_access_token(_cfg(access_token="shpat_pinned"))
    assert token == "shpat_pinned"
    assert calls == []


@pytest.mark.asyncio
async def test_mints_then_serves_from_cache(monkeypatch):
    calls: list = []
    _patch_client(monkeypatch, _mint_handler(calls))
    cfg = _cfg()

    first = await T.get_access_token(cfg)
    second = await T.get_access_token(cfg)

    assert first == second == "shpat_minted"
    assert len(calls) == 1, "second call must come from cache, not a second mint"


@pytest.mark.asyncio
async def test_mint_request_is_form_encoded_with_exactly_three_params(monkeypatch):
    """Shopify rejects a JSON body here with `invalid_request`, and scopes must
    NOT be sent -- they come from the released app version."""
    calls: list = []
    _patch_client(monkeypatch, _mint_handler(calls))
    await T.get_access_token(_cfg())

    req = calls[0]
    assert req.url.path == "/admin/oauth/access_token"
    assert req.headers["content-type"] == "application/x-www-form-urlencoded"
    body = dict(p.split("=", 1) for p in req.content.decode().split("&"))
    assert body == {
        "grant_type": "client_credentials",
        "client_id": "cid-123",
        "client_secret": "shpss_secret",
    }


@pytest.mark.asyncio
async def test_expiry_is_honoured_with_a_refresh_margin(monkeypatch):
    """A token inside the refresh margin must be re-minted rather than used
    to the last second, so a request cannot race the expiry."""
    calls: list = []
    _patch_client(monkeypatch, _mint_handler(calls))
    cfg = _cfg()
    await T.get_access_token(cfg)
    assert len(calls) == 1

    # Age the cached entry to just inside the margin.
    entry = T._cache[cfg.shop_domain]
    entry.expires_at = time.monotonic() + T._REFRESH_MARGIN_SECONDS - 1
    assert entry.usable is False

    await T.get_access_token(cfg)
    assert len(calls) == 2, "a token inside the refresh margin must be re-minted"


@pytest.mark.asyncio
async def test_concurrent_first_calls_mint_only_once(monkeypatch):
    """Without the lock, N simultaneous cold requests would each mint a token
    and burn Shopify's rate limit."""
    calls: list = []

    async def handler(request: httpx.Request) -> httpx.Response:
        await asyncio.sleep(0.02)
        calls.append(request)
        return httpx.Response(200, json={"access_token": "shpat_minted", "expires_in": 86399})

    _patch_client(monkeypatch, handler)
    cfg = _cfg()
    results = await asyncio.gather(*[T.get_access_token(cfg) for _ in range(8)])

    assert len(set(results)) == 1
    assert len(calls) == 1


@pytest.mark.asyncio
async def test_force_refresh_discards_the_cached_token(monkeypatch):
    """graphql.py uses this to recover from a 401 on a token that was revoked
    server-side before our own expiry estimate elapsed."""
    seq = iter(["shpat_first", "shpat_second"])
    calls: list = []

    def handler(request: httpx.Request) -> httpx.Response:
        calls.append(request)
        return httpx.Response(200, json={"access_token": next(seq), "expires_in": 86399})

    _patch_client(monkeypatch, handler)
    cfg = _cfg()

    assert await T.get_access_token(cfg) == "shpat_first"
    assert await T.get_access_token(cfg) == "shpat_first"  # cached
    assert await T.get_access_token(cfg, force_refresh=True) == "shpat_second"
    assert len(calls) == 2


@pytest.mark.asyncio
async def test_tokens_are_cached_per_shop(monkeypatch):
    """A multi-shop process must never hand one shop's token to another."""
    def handler(request: httpx.Request) -> httpx.Response:
        shop = request.url.host.split(".")[0]
        return httpx.Response(200, json={"access_token": f"shpat_{shop}", "expires_in": 86399})

    _patch_client(monkeypatch, handler)
    a = await T.get_access_token(_cfg(shop_domain="alpha.myshopify.com"))
    b = await T.get_access_token(_cfg(shop_domain="beta.myshopify.com"))
    assert a == "shpat_alpha"
    assert b == "shpat_beta"


@pytest.mark.asyncio
async def test_oauth_error_surfaces_the_shopify_error_code(monkeypatch):
    """The body is an HTML page, not JSON. `invalid_request` almost always
    means a stale client secret -- that has to reach the operator, not be
    swallowed as a generic failure."""
    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(400, text="<html><title>400 - Oauth error invalid_request</title></html>")

    _patch_client(monkeypatch, handler)
    with pytest.raises(ShopifyAuthError) as exc:
        await T.get_access_token(_cfg())
    assert "invalid_request" in str(exc.value)


@pytest.mark.asyncio
async def test_missing_credentials_raise_a_clear_configuration_error():
    with pytest.raises(ShopifyAuthError) as exc:
        await T.get_access_token(_cfg(client_id=None, client_secret=None))
    assert "SHOPIFY_ACCESS_TOKEN" in str(exc.value)


def test_can_mint_token_and_is_configured():
    """is_configured must be true when a token can be MINTED, not only when one
    is pasted -- otherwise shopify/factory.py silently falls back to the demo
    catalog on a correctly-configured store."""
    assert _cfg().can_mint_token is True
    assert _cfg().is_configured is True

    no_creds = _cfg(client_id=None, client_secret=None)
    assert no_creds.can_mint_token is False
    assert no_creds.is_configured is False

    pinned = _cfg(client_id=None, client_secret=None, access_token="shpat_pinned")
    assert pinned.can_mint_token is False
    assert pinned.is_configured is True
