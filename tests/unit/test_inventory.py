"""Unit tests for commerce/inventory.py:get_inventory -- always queries
Shopify live for the authoritative quantity and writes it back to the local
cache column (prompt.md s51: Shopify owns inventory). No test in this repo
currently exercises this function directly outside the prompt-injection
suite, which only covers the malformed/unresolvable-id path.
"""
from __future__ import annotations

from decimal import Decimal

import pytest

from agent_commerce.commerce import catalog as catalog_svc
from agent_commerce.commerce import inventory as inventory_svc
from agent_commerce.core.errors import NotFoundError
from tests.fakes import make_product_dto


@pytest.mark.asyncio
async def test_get_inventory_returns_live_shopify_quantity(identity_factory, db_session, fake_shopify):
    ctx = await identity_factory.build_context()
    dto = make_product_dto(title="Widget", price=Decimal("500"), inventory_quantity=7)
    fake_shopify.add_product(dto)
    product = await catalog_svc.upsert_product_projection(db_session, merchant_id=ctx.merchant_id, dto=dto)
    variant = product.variants[0]

    quantity = await inventory_svc.get_inventory(db_session, fake_shopify, variant_id=variant.id)
    assert quantity == 7


@pytest.mark.asyncio
async def test_get_inventory_writes_back_to_local_cache_column(identity_factory, db_session, fake_shopify):
    """A stale local inventory_quantity/available must be refreshed from the
    live Shopify read, since policy/engine.py's inventory check reads the
    cached column, not a live call."""
    ctx = await identity_factory.build_context()
    dto = make_product_dto(title="Widget", price=Decimal("500"), inventory_quantity=3)
    fake_shopify.add_product(dto)
    product = await catalog_svc.upsert_product_projection(db_session, merchant_id=ctx.merchant_id, dto=dto)
    variant = product.variants[0]
    assert variant.inventory_quantity == 3
    assert variant.available is True

    # Simulate the merchant's real Shopify store selling out. DTOs are frozen
    # (immutable) -- replace the seeded product with an updated copy rather
    # than mutating fields in place.
    updated_variant = dto.variants[0].model_copy(update={"inventory_quantity": 0, "available": False})
    updated_dto = dto.model_copy(update={"variants": [updated_variant]})
    fake_shopify.add_product(updated_dto)

    await inventory_svc.get_inventory(db_session, fake_shopify, variant_id=variant.id)

    await db_session.refresh(variant)
    assert variant.inventory_quantity == 0
    assert variant.available is False


@pytest.mark.asyncio
async def test_get_inventory_unknown_local_variant_id_raises_not_found(identity_factory, db_session, fake_shopify):
    with pytest.raises(NotFoundError):
        await inventory_svc.get_inventory(db_session, fake_shopify, variant_id="nonexistent-variant-id")


@pytest.mark.asyncio
async def test_get_inventory_variant_missing_on_shopify_side_raises_not_found(
    identity_factory, db_session, fake_shopify
):
    """A local ProductVariant row can exist while Shopify no longer knows the
    variant (e.g. deleted upstream) -- must not silently return a stale/None
    quantity as if it were zero."""
    ctx = await identity_factory.build_context()
    dto = make_product_dto(title="Widget", price=Decimal("500"), inventory_quantity=5)
    fake_shopify.add_product(dto)
    product = await catalog_svc.upsert_product_projection(db_session, merchant_id=ctx.merchant_id, dto=dto)
    variant = product.variants[0]

    del fake_shopify._products[dto.id]  # simulate the product vanishing upstream

    with pytest.raises(NotFoundError):
        await inventory_svc.get_inventory(db_session, fake_shopify, variant_id=variant.id)
