"""Smoke test for conftest.py fixtures -- not a feature test. If this fails,
every other test in the suite is broken by the same root cause."""
from __future__ import annotations

import pytest
from agent_commerce.core.types import Scope


@pytest.mark.asyncio
async def test_identity_factory_builds_usable_context(identity_factory):
    ctx = await identity_factory.build_context()
    assert ctx.user_id
    assert ctx.agent_id
    assert ctx.merchant_id
    assert ctx.agent_grant_id
    assert Scope.CATALOG_READ in ctx.scopes


@pytest.mark.asyncio
async def test_fake_shopify_seed_and_search(fake_shopify):
    from decimal import Decimal

    from tests.fakes import make_product_dto

    dto = make_product_dto(title="Black Hoodie", price=Decimal("1799"), category="clothing")
    fake_shopify.add_product(dto)

    results = await fake_shopify.search_products(query="hoodie")
    assert len(results) == 1
    assert results[0].title == "Black Hoodie"
