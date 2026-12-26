"""Catalog search/read. Queries the local projection (fast, indexable) which is
kept in sync from Shopify via webhooks (agent/... sync pipeline) or, if the
projection is empty/stale for a merchant, falls back to a live Shopify query
and upserts the result. Shopify remains authoritative; the local table is a
cache, never the other way around (prompt.md s9).
"""
from __future__ import annotations

from decimal import Decimal

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from agent_commerce.core.ports import ShopifyPort, ShopifyProductDTO
from agent_commerce.core.types import money_str
from agent_commerce.db.models import Product, ProductVariant


async def upsert_product_projection(session: AsyncSession, *, merchant_id: str, dto: ShopifyProductDTO) -> Product:
    product = await session.scalar(
        select(Product).where(Product.merchant_id == merchant_id, Product.shopify_product_id == dto.id)
    )
    if product is None:
        product = Product(merchant_id=merchant_id, shopify_product_id=dto.id, title=dto.title)
        session.add(product)

    product.title = dto.title
    product.description = dto.description
    product.vendor = dto.vendor
    product.category = dto.category
    product.tags = list(dto.tags)
    product.status = dto.status
    product.image_url = dto.image_url
    product.image_alt = dto.image_alt
    product.online_store_url = dto.online_store_url
    product.raw_json = dto.raw
    await session.flush()

    existing_variants = {v.shopify_variant_id: v for v in (await session.scalars(
        select(ProductVariant).where(ProductVariant.product_id == product.id)
    ))}
    for vdto in dto.variants:
        variant = existing_variants.get(vdto.id)
        if variant is None:
            variant = ProductVariant(product_id=product.id, shopify_variant_id=vdto.id, title=vdto.title)
            session.add(variant)
        variant.title = vdto.title
        variant.sku = vdto.sku
        variant.price_amount = vdto.price
        variant.currency = vdto.currency
        variant.inventory_quantity = vdto.inventory_quantity
        variant.inventory_tracked = vdto.inventory_tracked
        variant.available = vdto.available
        variant.raw_json = {}
    await session.flush()
    # Refresh the `variants` relationship so callers (search_catalog/get_product)
    # can access product.variants without triggering an async lazy-load
    # (SQLAlchemy's async ORM raises MissingGreenlet on an unawaited implicit
    # lazy load -- see db/models.py's Cart.items/Product.variants
    # lazy="selectin" comment for the model-level half of this fix).
    await session.refresh(product, attribute_names=["variants"])
    return product


async def search_catalog(
    session: AsyncSession,
    shopify: ShopifyPort,
    *,
    merchant_id: str,
    query: str | None = None,
    category: str | None = None,
    max_price: Decimal | None = None,
    limit: int = 20,
) -> list[dict]:
    """Live-query Shopify (source of truth) and refresh the local projection.
    Filtering by max_price/category happens here in trusted code, never inside
    the LLM prompt -- the agent only ever sees products that already satisfy any
    numeric constraint it asked for."""
    dtos = await shopify.search_products(query=query, category=category, limit=limit)
    products = [await upsert_product_projection(session, merchant_id=merchant_id, dto=dto) for dto in dtos]

    results = []
    for product in products:
        variants = [v for v in product.variants if (max_price is None or v.price_amount <= max_price)]
        if not variants and product.variants and max_price is not None:
            continue
        results.append(_serialize_product(product, variants))
    return results


async def get_product(
    session: AsyncSession, shopify: ShopifyPort, *, merchant_id: str, product_id: str
) -> dict | None:
    """`product_id` here is OUR local Product.id -- the id returned by
    search_catalog -- not a raw Shopify gid. Re-syncs from Shopify by looking
    up the local row's shopify_product_id first, so a stale local price is
    never served without at least attempting a refresh (best-effort: if the
    live Shopify call fails, falls back to the local projection rather than
    erroring, since callers like the agent runtime expect a read tool to be
    resilient)."""
    product = await session.get(Product, product_id)
    if product is None:
        return None

    dto = await shopify.get_product(product.shopify_product_id)
    if dto is not None:
        product = await upsert_product_projection(session, merchant_id=merchant_id, dto=dto)
    else:
        await session.refresh(product, attribute_names=["variants"])

    return _serialize_product(product, product.variants)


def _serialize_product(product: Product, variants: list[ProductVariant]) -> dict:
    return {
        "product_id": product.id,
        "title": product.title,
        "description": product.description,
        "vendor": product.vendor,
        "category": product.category,
        "tags": product.tags,
        "image_url": product.image_url,
        "image_alt": product.image_alt,
        "online_store_url": product.online_store_url,
        "variants": [
            {
                "variant_id": v.id,
                "title": v.title,
                "price": money_str(v.price_amount),
                "currency": v.currency,
                "available": v.available,
                "inventory_quantity": v.inventory_quantity,
            }
            for v in variants
        ],
    }
