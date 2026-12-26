"""Regression tests for three defects an external MCP client (Claude Code)
surfaced that the dashboard chat never hit.

1. Explicit `null` for a defaulted field was a type error rather than
   "use the default". LLM callers routinely fill every declared parameter,
   so `{"limit": null, "status": null}` -- a well-formed call -- was rejected
   with "Input should be a valid integer".

2. A client with no cart_id in context had no way to find one. get_cart
   requires an id it cannot obtain, so the model invented `"user_cart_id"`,
   got not_found, and the cart appeared permanently empty.
"""
from __future__ import annotations

from decimal import Decimal

import pytest
from agent_commerce.commerce import cart as cart_svc
from agent_commerce.commerce import catalog as catalog_svc
from agent_commerce.config import get_config
from agent_commerce.core.errors import ValidationError
from agent_commerce.core.types import Scope
from agent_commerce.mcp.tools import execute_tool
from agent_commerce.security.validation import validate_tool_input

from tests.fakes import make_product_dto


# --------------------------------------------------------------------------
# 1. explicit nulls
# --------------------------------------------------------------------------


@pytest.mark.parametrize(
    "tool_name,raw,field,expected_default",
    [
        # The exact payload from the reported failure.
        ("list_approvals", {"limit": None, "status": None}, "limit", 50),
        ("search_catalog", {"query": "hoodie", "category": None, "max_price": None, "limit": None}, "limit", 20),
        ("get_order_history", {"limit": None}, "limit", 50),
        ("get_growth_insights", {"window_days": None}, "window_days", 30),
        ("seed_synthetic_data", {"order_count": None}, "order_count", 30),
    ],
)
def test_explicit_null_falls_back_to_default(tool_name, raw, field, expected_default):
    validated = validate_tool_input(tool_name, raw)
    assert getattr(validated, field) == expected_default


def test_explicit_values_are_not_clobbered_by_the_null_stripping():
    """The fix must only drop Nones -- a real value still wins over the default."""
    validated = validate_tool_input("list_approvals", {"limit": 5, "status": "PENDING"})
    assert validated.limit == 5
    assert validated.status == "PENDING"


def test_null_stripping_does_not_weaken_the_allowlist():
    """extra="forbid" is the enforcement mechanism for the tool allowlist
    (prompt.md s33); dropping Nones must not let a smuggled field through."""
    with pytest.raises(ValidationError):
        validate_tool_input("search_catalog", {"query": "x", "sql": "DROP TABLE users"})


def test_a_null_valued_smuggled_field_passes_no_value_through():
    """`{"sql": null}` is dropped rather than accepted -- either behaviour is
    safe, but pin it so the intent is explicit: no value reaches the handler."""
    validated = validate_tool_input("search_catalog", {"query": "x", "sql": None})
    assert not hasattr(validated, "sql")
    assert validated.query == "x"


def test_null_for_a_genuinely_required_field_still_fails():
    """The fix must not turn a missing required argument into a silent pass."""
    with pytest.raises(ValidationError):
        validate_tool_input("get_product", {"product_id": None})


# --------------------------------------------------------------------------
# 2. cart discovery
# --------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_get_active_cart_returns_null_when_user_has_no_cart(
    identity_factory, db_session, fake_shopify, fake_razorpay
):
    """A fresh conversation must get a usable answer, not an error to
    interpret -- that is what pushed the model into inventing a cart_id."""
    ctx = await identity_factory.build_context()
    result = await execute_tool(
        db_session, shopify=fake_shopify, razorpay=fake_razorpay, config=get_config(), ctx=ctx,
        tool_name="get_active_cart", raw_arguments={},
    )
    assert result["cart_id"] is None
    assert result["items"] == []
    assert result["next_step"] == "create_cart"


@pytest.mark.asyncio
async def test_get_active_cart_finds_an_existing_cart_without_an_id(
    identity_factory, db_session, fake_shopify, fake_razorpay
):
    """The core fix: the agent can recover a cart it has no id for, which is
    what made the cart look permanently empty across conversations."""
    ctx = await identity_factory.build_context()
    dto = make_product_dto(title="Black Hoodie", price=Decimal("999"))
    fake_shopify.add_product(dto)
    product = await catalog_svc.upsert_product_projection(db_session, merchant_id=ctx.merchant_id, dto=dto)
    created = await cart_svc.create_cart(
        db_session, ctx, lines=[{"variant_id": product.variants[0].id, "quantity": 2}]
    )

    found = await execute_tool(
        db_session, shopify=fake_shopify, razorpay=fake_razorpay, config=get_config(), ctx=ctx,
        tool_name="get_active_cart", raw_arguments={},
    )
    assert found["cart_id"] == created.id
    assert len(found["items"]) == 1
    assert found["items"][0]["quantity"] == 2


@pytest.mark.asyncio
async def test_get_active_cart_never_returns_another_users_cart(
    identity_factory, db_session, fake_shopify, fake_razorpay
):
    """Discovery must not become a cross-user read: it is scoped to
    ctx.user_id, the same boundary require_ownership enforces elsewhere."""
    ctx_a = await identity_factory.build_context()
    dto = make_product_dto(title="Shared Item", price=Decimal("500"))
    fake_shopify.add_product(dto)
    product = await catalog_svc.upsert_product_projection(db_session, merchant_id=ctx_a.merchant_id, dto=dto)
    cart_a = await cart_svc.create_cart(
        db_session, ctx_a, lines=[{"variant_id": product.variants[0].id, "quantity": 1}]
    )

    ctx_b = await identity_factory.build_context()
    found = await execute_tool(
        db_session, shopify=fake_shopify, razorpay=fake_razorpay, config=get_config(), ctx=ctx_b,
        tool_name="get_active_cart", raw_arguments={},
    )
    assert found["cart_id"] != cart_a.id
    assert found["cart_id"] is None


@pytest.mark.asyncio
async def test_get_active_cart_requires_cart_read_scope(
    identity_factory, db_session, fake_shopify, fake_razorpay
):
    from agent_commerce.core.errors import ScopeError

    ctx = await identity_factory.build_context(scopes=[Scope.CATALOG_READ])
    with pytest.raises(ScopeError):
        await execute_tool(
            db_session, shopify=fake_shopify, razorpay=fake_razorpay, config=get_config(), ctx=ctx,
            tool_name="get_active_cart", raw_arguments={},
        )


@pytest.mark.asyncio
async def test_get_active_cart_returns_the_newest_active_cart(
    identity_factory, db_session, fake_shopify, fake_razorpay
):
    """With several carts, discovery should land on the one the user is
    actually working in."""
    ctx = await identity_factory.build_context()
    dto = make_product_dto(title="Widget", price=Decimal("300"))
    fake_shopify.add_product(dto)
    product = await catalog_svc.upsert_product_projection(db_session, merchant_id=ctx.merchant_id, dto=dto)
    variant_id = product.variants[0].id

    await cart_svc.create_cart(db_session, ctx, lines=[{"variant_id": variant_id, "quantity": 1}])
    newest = await cart_svc.create_cart(db_session, ctx, lines=[{"variant_id": variant_id, "quantity": 3}])

    found = await execute_tool(
        db_session, shopify=fake_shopify, razorpay=fake_razorpay, config=get_config(), ctx=ctx,
        tool_name="get_active_cart", raw_arguments={},
    )
    assert found["cart_id"] == newest.id
