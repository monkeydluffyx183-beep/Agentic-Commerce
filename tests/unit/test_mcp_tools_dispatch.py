"""Unit tests for mcp/tools.py's execute_tool dispatcher (prompt.md s14/s33/s34):
unknown tools and malformed arguments are rejected before any commerce logic
runs, missing scopes deny MONEY-classified tools, and a full happy-path
search->cart->checkout->pay sequence proves the trusted amount sent to
Razorpay can never have come from the raw_arguments dict (no tool even accepts
an amount field).
"""
from __future__ import annotations

from decimal import Decimal

import pytest
from agent_commerce.config import get_config
from agent_commerce.core.errors import ScopeError, ToolNotAllowedError, ValidationError
from agent_commerce.core.types import CheckoutStatus, PolicyDecision, Scope
from agent_commerce.mcp.tools import execute_tool

from tests.fakes import make_product_dto


@pytest.mark.asyncio
async def test_unknown_tool_name_raises_tool_not_allowed(identity_factory, db_session, fake_shopify, fake_razorpay):
    ctx = await identity_factory.build_context()
    with pytest.raises(ToolNotAllowedError):
        await execute_tool(
            db_session, shopify=fake_shopify, razorpay=fake_razorpay, config=get_config(), ctx=ctx,
            tool_name="run_arbitrary_graphql", raw_arguments={"query": "{ shop { name } }"},
        )


@pytest.mark.asyncio
async def test_extra_unexpected_argument_field_raises_validation_error(
    identity_factory, db_session, fake_shopify, fake_razorpay
):
    """Proves extra="forbid" enforcement (prompt.md s33): a tool call carrying a
    field the schema doesn't declare -- here, an attempt to smuggle a raw SQL
    string through search_catalog -- is rejected before catalog_svc.search_catalog
    is ever called."""
    ctx = await identity_factory.build_context()
    with pytest.raises(ValidationError):
        await execute_tool(
            db_session, shopify=fake_shopify, razorpay=fake_razorpay, config=get_config(), ctx=ctx,
            tool_name="search_catalog",
            raw_arguments={"query": "hoodie", "sql": "DROP TABLE users; --"},
        )


@pytest.mark.asyncio
async def test_extra_field_on_complete_checkout_also_rejected(
    identity_factory, db_session, fake_shopify, fake_razorpay
):
    """Same enforcement on the MONEY-classified tool specifically -- an agent
    cannot smuggle e.g. an amount override through complete_checkout."""
    ctx = await identity_factory.build_context()
    with pytest.raises(ValidationError):
        await execute_tool(
            db_session, shopify=fake_shopify, razorpay=fake_razorpay, config=get_config(), ctx=ctx,
            tool_name="complete_checkout",
            raw_arguments={"checkout_id": "fake-id", "amount": "1"},
        )


@pytest.mark.asyncio
async def test_money_tool_without_payment_scope_denied(identity_factory, db_session, fake_shopify, fake_razorpay):
    scopes = [s for s in Scope if s != Scope.PAYMENT_REQUEST]
    ctx = await identity_factory.build_context(scopes=scopes)
    with pytest.raises(ScopeError):
        await execute_tool(
            db_session, shopify=fake_shopify, razorpay=fake_razorpay, config=get_config(), ctx=ctx,
            tool_name="complete_checkout", raw_arguments={"checkout_id": "fake-id"},
        )


@pytest.mark.asyncio
async def test_money_tool_scope_check_happens_before_touching_checkout(
    identity_factory, db_session, fake_shopify, fake_razorpay
):
    """The scope check in execute_tool fires even for a checkout_id that does
    not exist -- proving it happens before any commerce/* lookup, not as a
    side effect of a NotFoundError."""
    scopes = [s for s in Scope if s != Scope.PAYMENT_REQUEST]
    ctx = await identity_factory.build_context(scopes=scopes)
    with pytest.raises(ScopeError):
        await execute_tool(
            db_session, shopify=fake_shopify, razorpay=fake_razorpay, config=get_config(), ctx=ctx,
            tool_name="complete_checkout", raw_arguments={"checkout_id": "does-not-exist-at-all"},
        )


@pytest.mark.asyncio
async def test_happy_path_search_to_complete_checkout_amount_is_trusted(
    identity_factory, db_session, fake_shopify, fake_razorpay
):
    """Full ALLOW-path sequence: search_catalog -> create_cart -> create_checkout
    -> complete_checkout, entirely through execute_tool, and asserts the amount
    Razorpay actually received exactly matches the checkout's trusted total --
    never something the raw_arguments dict could have smuggled in, since no
    tool in the allowlist even has an amount field."""
    ctx = await identity_factory.build_context()  # default policy allows this amount
    dto = make_product_dto(title="Black Hoodie", price=Decimal("999"), category="clothing")
    fake_shopify.add_product(dto)

    search_result = await execute_tool(
        db_session, shopify=fake_shopify, razorpay=fake_razorpay, config=get_config(), ctx=ctx,
        tool_name="search_catalog", raw_arguments={"query": "hoodie"},
    )
    assert len(search_result["products"]) == 1
    variant_id = search_result["products"][0]["variants"][0]["variant_id"]

    cart_result = await execute_tool(
        db_session, shopify=fake_shopify, razorpay=fake_razorpay, config=get_config(), ctx=ctx,
        tool_name="create_cart", raw_arguments={"lines": [{"variant_id": variant_id, "quantity": 1}]},
    )
    cart_id = cart_result["cart_id"]

    checkout_result = await execute_tool(
        db_session, shopify=fake_shopify, razorpay=fake_razorpay, config=get_config(), ctx=ctx,
        tool_name="create_checkout", raw_arguments={"cart_id": cart_id},
    )
    assert checkout_result["status"] == CheckoutStatus.APPROVED.value
    assert checkout_result["decision_record"]["decision"] == PolicyDecision.ALLOW.value
    checkout_id = checkout_result["checkout_id"]
    trusted_total = checkout_result["total_amount"]
    assert trusted_total == "999.00" or trusted_total == "999"

    pay_result = await execute_tool(
        db_session, shopify=fake_shopify, razorpay=fake_razorpay, config=get_config(), ctx=ctx,
        tool_name="complete_checkout", raw_arguments={"checkout_id": checkout_id},
    )
    assert pay_result["status"] == "payment_pending"
    assert Decimal(pay_result["amount"]) == Decimal(trusted_total)

    # Verify the amount Razorpay actually stored matches the checkout total
    # exactly, in minor units (paise) -- 999 INR == 99900 paise.
    rp_order_id = pay_result["razorpay_order_id"]
    rp_order = await fake_razorpay.fetch_order(rp_order_id)
    assert rp_order.amount_minor_units == 99900
    assert rp_order.currency == "INR"


@pytest.mark.asyncio
async def test_complete_checkout_tool_input_has_no_amount_field(identity_factory, db_session):
    """Structural guarantee backing the happy-path test above: complete_checkout's
    schema literally has no field the caller could use to influence the amount."""
    from agent_commerce.security.validation import CompleteCheckoutInput

    fields = set(CompleteCheckoutInput.model_fields.keys())
    assert fields == {"checkout_id"}
