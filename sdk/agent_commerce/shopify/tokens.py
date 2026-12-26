"""Shopify Admin API access-token minting and caching.

Why this module exists: since January 2026 Shopify no longer issues
non-expiring `shpat_` tokens for custom apps. Every token the client-credentials
grant returns lasts ~24 hours (`expires_in: 86399`). Pasting one into
`SHOPIFY_ACCESS_TOKEN` therefore breaks the app overnight, every night --
observed directly as a 401 mid-session with
"Shopify Admin API rejected the access token".

So the app mints its own. Given a client id + secret it calls the
client-credentials grant, caches the token in-process, and refreshes it
shortly before expiry. A static `SHOPIFY_ACCESS_TOKEN` still works and takes
precedence when set, so nothing about the existing setup breaks.

Cache lives at module level, not on the client: `api/app/deps.py:get_shopify_port`
builds a fresh ShopifyClient per request, so an instance-level cache would
never be reused and every request would mint a new token.
"""
from __future__ import annotations

import asyncio
import time
from dataclasses import dataclass

import httpx

from agent_commerce.config import ShopifyConfig
from agent_commerce.core.errors import ShopifyAuthError

# Refresh this many seconds before the token actually expires, so a request
# that starts just under the wire does not race the expiry.
_REFRESH_MARGIN_SECONDS = 300

_TOKEN_REQUEST_TIMEOUT = httpx.Timeout(20.0, connect=10.0)


@dataclass(slots=True)
class _CachedToken:
    token: str
    expires_at: float  # monotonic clock, not wall clock -- immune to clock changes

    @property
    def usable(self) -> bool:
        return time.monotonic() < self.expires_at - _REFRESH_MARGIN_SECONDS


# Keyed by shop domain so a multi-shop process never hands one shop's token to
# another. The lock makes concurrent first-requests mint once rather than N times.
_cache: dict[str, _CachedToken] = {}
_locks: dict[str, asyncio.Lock] = {}


def _lock_for(shop_domain: str) -> asyncio.Lock:
    lock = _locks.get(shop_domain)
    if lock is None:
        lock = _locks[shop_domain] = asyncio.Lock()
    return lock


async def _mint(config: ShopifyConfig) -> _CachedToken:
    """Exchange client credentials for a fresh Admin API access token.

    Form-encoded, exactly three parameters -- Shopify rejects a JSON body here
    with `invalid_request`. Scopes are NOT sent: they come from the app version
    released in the Dev Dashboard, and the `scope` field in the response is
    only a readback of that.
    """
    url = f"https://{config.shop_domain}/admin/oauth/access_token"
    try:
        async with httpx.AsyncClient(timeout=_TOKEN_REQUEST_TIMEOUT) as client:
            response = await client.post(
                url,
                data={
                    "grant_type": "client_credentials",
                    "client_id": config.client_id,
                    "client_secret": config.client_secret,
                },
            )
    except httpx.HTTPError as exc:
        raise ShopifyAuthError(f"could not reach Shopify to mint an access token: {exc}") from exc

    if response.status_code != 200:
        # The body is an HTML error page, not JSON. Surface the OAuth error
        # code where present -- `invalid_request` almost always means a stale
        # client secret, and `shop_not_permitted` means the app and store are
        # not in the same Shopify organization (the client-credentials grant
        # only works within one org).
        import re

        match = re.search(r"Oauth error (\w+)", response.text)
        detail = match.group(1) if match else f"HTTP {response.status_code}"
        raise ShopifyAuthError(
            f"Shopify refused to mint an access token ({detail}). Check "
            "SHOPIFY_CLIENT_ID / SHOPIFY_CLIENT_SECRET are current, that the app is "
            "installed on this store, and that app and store are in the same "
            "Shopify organization.",
            status_code=response.status_code,
        )

    payload = response.json()
    token = payload.get("access_token")
    if not token:
        raise ShopifyAuthError("Shopify's token response contained no access_token")
    # Shopify documents expires_in as always 86399; default defensively rather
    # than assuming the field is present.
    expires_in = int(payload.get("expires_in") or 86399)
    return _CachedToken(token=token, expires_at=time.monotonic() + expires_in)


async def get_access_token(config: ShopifyConfig, *, force_refresh: bool = False) -> str:
    """The token to send as `X-Shopify-Access-Token`.

    A static `SHOPIFY_ACCESS_TOKEN` wins when set -- that keeps an existing
    working setup unchanged, and lets someone pin a specific token
    deliberately. Otherwise mint from client credentials and cache.

    `force_refresh` discards the cached token first; `graphql.py` uses it to
    recover from a 401 caused by a token revoked or expired server-side
    before our own expiry estimate ran out.
    """
    if config.access_token:
        return config.access_token

    if not config.can_mint_token:
        raise ShopifyAuthError(
            "Shopify is not configured: set SHOPIFY_ACCESS_TOKEN, or "
            "SHOPIFY_CLIENT_ID + SHOPIFY_CLIENT_SECRET so a token can be minted."
        )

    shop = config.shop_domain or ""
    async with _lock_for(shop):
        if force_refresh:
            _cache.pop(shop, None)
        cached = _cache.get(shop)
        if cached is not None and cached.usable:
            return cached.token
        minted = await _mint(config)
        _cache[shop] = minted
        return minted.token


def reset_token_cache() -> None:
    """Drop every cached token. For tests, and for a config reload."""
    _cache.clear()
    _locks.clear()
