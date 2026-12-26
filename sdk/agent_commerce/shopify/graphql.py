"""Thin GraphQL-over-HTTP transport for the Shopify Admin API.

This is the ONLY module that makes an HTTP request to Shopify -- shopify/client.py
builds queries/variables and hands them here; shopify/adapters.py maps the
raw JSON this returns into typed DTOs. Keeping the transport this narrow means
adapters.py can be unit-tested against fixture JSON with zero network access
(tests/unit/test_shopify_adapters.py).
"""
from __future__ import annotations

import re
from typing import Any

import httpx

from agent_commerce.config import ShopifyConfig
from agent_commerce.core.errors import (
    ShopifyAPIError,
    ShopifyAuthError,
    ShopifyProtectedDataError,
)
from agent_commerce.shopify.tokens import get_access_token

_REQUEST_TIMEOUT = httpx.Timeout(30.0, connect=10.0)


class ShopifyGraphQLClient:
    """Executes a single GraphQL request against
    `https://{shop_domain}/admin/api/{api_version}/graphql.json`, authenticated
    via the `X-Shopify-Access-Token` header (custom/private app token -- see
    docs/ARCHITECTURE.md "Shopify integration boundary")."""

    def __init__(self, config: ShopifyConfig) -> None:
        if not config.is_configured:
            raise ValueError(
                "ShopifyGraphQLClient requires SHOPIFY_SHOP_DOMAIN plus either "
                "SHOPIFY_ACCESS_TOKEN or SHOPIFY_CLIENT_ID/SHOPIFY_CLIENT_SECRET"
            )
        self._config = config
        self._url = f"https://{config.shop_domain}/admin/api/{config.api_version}/graphql.json"

    async def _post(self, query: str, variables: dict[str, Any] | None, token: str) -> httpx.Response:
        async with httpx.AsyncClient(timeout=_REQUEST_TIMEOUT) as client:
            try:
                return await client.post(
                    self._url,
                    json={"query": query, "variables": variables or {}},
                    headers={
                        "X-Shopify-Access-Token": token,
                        "Content-Type": "application/json",
                    },
                )
            except httpx.HTTPError as exc:
                raise ShopifyAPIError(f"Shopify Admin API request failed: {exc}") from exc

    async def execute(self, query: str, variables: dict[str, Any] | None = None) -> dict[str, Any]:
        """Returns the `data` object on success. Raises ShopifyAuthError for a
        401/403 (bad/expired token) and ShopifyAPIError for any other
        transport failure, a non-2xx response, top-level GraphQL `errors`, or
        a mutation's own `userErrors` -- never returns a partially-valid
        payload silently.

        On a 401 with a minted token, retries ONCE with a freshly minted one.
        Shopify's tokens last ~24h and can also be invalidated server-side
        before our own expiry estimate elapses (secret rotated, app
        reinstalled); without this, that surfaces as a hard failure mid-session
        even though a valid token is one request away. A 403 is NOT retried --
        that is a scope/permission problem, and re-minting would produce the
        identical token and the identical refusal.
        """
        token = await get_access_token(self._config)
        response = await self._post(query, variables, token)

        if response.status_code == 401 and not self._config.access_token:
            token = await get_access_token(self._config, force_refresh=True)
            response = await self._post(query, variables, token)

        if response.status_code in (401, 403):
            hint = (
                "the minted token was rejected -- check the app is still installed on this "
                "store and SHOPIFY_CLIENT_SECRET is current"
                if not self._config.access_token
                else "SHOPIFY_ACCESS_TOKEN may be invalid, expired, or missing a required scope"
            )
            raise ShopifyAuthError(
                f"Shopify Admin API rejected the access token (HTTP {response.status_code}) -- {hint}",
                status_code=response.status_code,
            )
        if response.status_code >= 400:
            raise ShopifyAPIError(
                f"Shopify Admin API returned HTTP {response.status_code}: {response.text[:500]}",
                status_code=response.status_code,
            )

        payload = response.json()
        if payload.get("errors"):
            raise _graphql_error(payload["errors"])

        data = payload.get("data")
        if data is None:
            raise ShopifyAPIError("Shopify Admin API response had no 'data' field")
        return data


# Shopify gates Order/DraftOrder/Customer behind "protected customer data"
# approval, which is a toggle in the app's Dev Dashboard settings -- separate
# from OAuth scopes, so a correctly-scoped token still gets ACCESS_DENIED. The
# raw GraphQL payload for this is a wall of JSON that reads like a code bug, so
# it is translated into the actual remedy.
_PROTECTED_DATA_HELP = (
    "Shopify has not approved this app to access {objects}. This is the "
    "'Protected customer data' setting on your app (Dev Dashboard -> your app "
    "-> API access / Protected customer data), NOT an OAuth scope -- a token "
    "with the right scopes still gets denied until it is enabled. Apps "
    "installed only on a development store can enable it immediately with no "
    "Shopify review. Catalog browsing works without it; Draft Orders (used for "
    "checkout) and Order reads do not."
)


def _graphql_error(errors: list[dict[str, Any]]) -> ShopifyAPIError:
    """Maps a GraphQL `errors` array to the clearest ShopifyAPIError available."""
    access_denied = [
        e for e in errors if (e.get("extensions") or {}).get("code") == "ACCESS_DENIED"
    ]
    if access_denied:
        # Word-boundary match, not a substring test: "Order" is a substring of
        # "DraftOrder", so a plain `in` check reported both objects when Shopify
        # had only denied one.
        objects = sorted(
            {
                obj
                for e in access_denied
                for obj in _OBJECT_NAMES
                if re.search(rf"\b{obj}\b", str(e.get("message", "")))
            }
        )
        return ShopifyProtectedDataError(
            _PROTECTED_DATA_HELP.format(objects=" and ".join(objects) or "this resource"),
            shopify_errors=errors,
        )
    messages = "; ".join(str(e.get("message", e)) for e in errors)
    return ShopifyAPIError(f"Shopify Admin API error: {messages}", shopify_errors=errors)


_OBJECT_NAMES = ("DraftOrder", "Order", "Customer")


def raise_for_user_errors(payload: dict[str, Any], *, mutation_name: str) -> None:
    """Every Shopify Admin GraphQL mutation returns its own `userErrors: [{field,
    message}]` list separate from top-level GraphQL errors -- a request can be
    syntactically valid and still fail business validation (e.g. an unknown
    variantId in a draft order line item). Callers pass the mutation's own
    result object (payload[mutation_name])."""
    result = payload.get(mutation_name) or {}
    user_errors = result.get("userErrors") or []
    if user_errors:
        raise ShopifyAPIError(f"Shopify {mutation_name} rejected the request: {user_errors}")
