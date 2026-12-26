"""Inventory read. Always queries Shopify live for the authoritative quantity;
the local `product_variants.inventory_quantity` column is only a cached hint for
search/policy context (prompt.md s51: Shopify owns inventory).

`variant_id` here is OUR local ProductVariant.id -- the same id search_catalog/
get_product return -- not a raw Shopify gid. Resolved to shopify_variant_id
before calling the port, then the fresh quantity is written back to the local
cache column so policy/engine.py's inventory check reads an up-to-date value.
"""
from __future__ import annotations

from sqlalchemy.ext.asyncio import AsyncSession

from agent_commerce.core.errors import NotFoundError
from agent_commerce.core.ports import ShopifyPort
from agent_commerce.db.models import ProductVariant


async def get_inventory(session: AsyncSession, shopify: ShopifyPort, *, variant_id: str) -> int:
    variant = await session.get(ProductVariant, variant_id)
    if variant is None:
        raise NotFoundError(f"variant {variant_id} not found", variant_id=variant_id)

    quantity = await shopify.get_inventory(variant.shopify_variant_id)
    if quantity is None:
        raise NotFoundError(f"variant {variant_id} not found on Shopify", variant_id=variant_id)

    variant.inventory_quantity = quantity
    variant.available = quantity > 0
    await session.flush()
    return quantity
