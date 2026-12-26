"""Single decision point for which ShopifyPort implementation is active.

Real Shopify credentials (SHOPIFY_SHOP_DOMAIN + SHOPIFY_ACCESS_TOKEN) select
shopify.client.ShopifyClient (real Admin API GraphQL calls). Their absence
selects shopify.demo_data.DemoShopifyClient (dynamic Faker-generated catalog)
so the rest of the system -- commerce/*, mcp/*, agent/*, the FastAPI app -- is
fully runnable before credentials are provided (prompt.md s72: "continue
development without those credentials wherever possible").

Both api/app/deps.py (REST) and mcp/server.py (MCP transport) must call this
function rather than deciding independently, so the two transports never
diverge on which catalog is active.
"""
from __future__ import annotations

from agent_commerce.config import ShopifyConfig
from agent_commerce.core.ports import ShopifyPort

_demo_singleton: ShopifyPort | None = None


def build_shopify_client(config: ShopifyConfig) -> ShopifyPort:
    if config.is_configured:
        from agent_commerce.shopify.client import ShopifyClient

        return ShopifyClient(config)

    # A process-wide singleton demo catalog: product/variant ids must stay
    # stable across requests within a run (a cart created against one id must
    # still resolve against the same id on the next call).
    global _demo_singleton
    if _demo_singleton is None:
        from agent_commerce.shopify.demo_data import DemoShopifyClient

        _demo_singleton = DemoShopifyClient()
    return _demo_singleton
