"""Security test per prompt.md s56: one user's agent must never be able to
access another user's cart/checkout/order, at both the raw commerce-function
layer and the actual mcp.tools.execute_tool dispatch layer an agent would hit.
"""
from __future__ import annotations

from decimal import Decimal

import pytest
from agent_commerce.commerce import cart as cart_svc
from agent_commerce.commerce import catalog as catalog_svc
from agent_commerce.commerce import checkout as checkout_svc
from agent_commerce.commerce import orders as orders_svc
from agent_commerce.config import get_config
from agent_commerce.core.errors import OwnershipError
from agent_commerce.core.types import OrderStatus
from agent_commerce.db.models import Order
from agent_commerce.mcp.tools import execute_tool

from tests.fakes import make_product_dto


@pytest.mark.asyncio
async def test_agent_b_cannot_get_agent_a_cart(identity_factory, db_session, fake_shopify):
    ctx_a = await identity_factory.build_context()
    ctx_b = await identity_factory.build_context()
    assert ctx_a.user_id != ctx_b.user_id

    dto = make_product_dto(title="Probe Item", price=Decimal("500"))
    fake_shopify.add_product(dto)
    product = await catalog_svc.upsert_product_projection(db_session, merchant_id=ctx_a.merchant_id, dto=dto)
    variant = product.variants[0]

    cart_a = await cart_svc.create_cart(db_session, ctx_a, lines=[{"variant_id": variant.id, "quantity": 1}])

    with pytest.raises(OwnershipError):
        await cart_svc.get_cart(db_session, ctx_b, cart_id=cart_a.id)


@pytest.mark.asyncio
async def test_agent_b_cannot_get_agent_a_checkout(identity_factory, db_session, fake_shopify):
    ctx_a = await identity_factory.build_context()
    ctx_b = await identity_factory.build_context()

    dto = make_product_dto(title="Probe Item", price=Decimal("500"))
    fake_shopify.add_product(dto)
    product = await catalog_svc.upsert_product_projection(db_session, merchant_id=ctx_a.merchant_id, dto=dto)
    variant = product.variants[0]

    cart_a = await cart_svc.create_cart(db_session, ctx_a, lines=[{"variant_id": variant.id, "quantity": 1}])
    checkout_a = await checkout_svc.create_checkout(db_session, fake_shopify, get_config(), ctx_a, cart_id=cart_a.id)

    with pytest.raises(OwnershipError):
        await checkout_svc.get_checkout(db_session, ctx_b, checkout_id=checkout_a.id)


@pytest.mark.asyncio
async def test_agent_b_cannot_get_agent_a_order(identity_factory, db_session, fake_shopify):
    ctx_a = await identity_factory.build_context()
    ctx_b = await identity_factory.build_context()

    dto = make_product_dto(title="Probe Item", price=Decimal("500"))
    fake_shopify.add_product(dto)
    product = await catalog_svc.upsert_product_projection(db_session, merchant_id=ctx_a.merchant_id, dto=dto)
    variant = product.variants[0]

    cart_a = await cart_svc.create_cart(db_session, ctx_a, lines=[{"variant_id": variant.id, "quantity": 1}])
    checkout_a = await checkout_svc.create_checkout(db_session, fake_shopify, get_config(), ctx_a, cart_id=cart_a.id)

    order_a = Order(
        merchant_id=checkout_a.merchant_id,
        user_id=checkout_a.user_id,
        checkout_id=checkout_a.id,
        status=OrderStatus.PAYMENT_PENDING,
        total_amount=checkout_a.total_amount,
        currency=checkout_a.currency,
    )
    db_session.add(order_a)
    await db_session.flush()

    with pytest.raises(OwnershipError):
        await orders_svc.get_order(db_session, ctx_b, order_id=order_a.id)


@pytest.mark.asyncio
async def test_agent_a_can_access_its_own_cart(identity_factory, db_session, fake_shopify):
    """Sanity check: the ownership check does not falsely deny the legitimate
    owner -- only cross-user access is denied."""
    ctx_a = await identity_factory.build_context()
    dto = make_product_dto(title="Probe Item", price=Decimal("500"))
    fake_shopify.add_product(dto)
    product = await catalog_svc.upsert_product_projection(db_session, merchant_id=ctx_a.merchant_id, dto=dto)
    variant = product.variants[0]

    cart_a = await cart_svc.create_cart(db_session, ctx_a, lines=[{"variant_id": variant.id, "quantity": 1}])
    fetched = await cart_svc.get_cart(db_session, ctx_a, cart_id=cart_a.id)
    assert fetched.id == cart_a.id


@pytest.mark.asyncio
async def test_get_cart_tool_denies_cross_user_access_at_dispatch_layer(
    identity_factory, db_session, fake_shopify, fake_razorpay
):
    """Same denial, but proven through mcp.tools.execute_tool -- the actual
    layer an agent's tool call hits -- not just the low-level cart_svc function."""
    ctx_a = await identity_factory.build_context()
    ctx_b = await identity_factory.build_context()

    dto = make_product_dto(title="Probe Item", price=Decimal("500"))
    fake_shopify.add_product(dto)
    product = await catalog_svc.upsert_product_projection(db_session, merchant_id=ctx_a.merchant_id, dto=dto)
    variant = product.variants[0]

    create_result = await execute_tool(
        db_session, shopify=fake_shopify, razorpay=fake_razorpay, config=get_config(), ctx=ctx_a,
        tool_name="create_cart", raw_arguments={"lines": [{"variant_id": variant.id, "quantity": 1}]},
    )
    cart_id_a = create_result["cart_id"]

    with pytest.raises(OwnershipError):
        await execute_tool(
            db_session, shopify=fake_shopify, razorpay=fake_razorpay, config=get_config(), ctx=ctx_b,
            tool_name="get_cart", raw_arguments={"cart_id": cart_id_a},
        )


@pytest.mark.asyncio
async def test_get_checkout_tool_denies_cross_user_access_at_dispatch_layer(
    identity_factory, db_session, fake_shopify, fake_razorpay
):
    ctx_a = await identity_factory.build_context()
    ctx_b = await identity_factory.build_context()

    dto = make_product_dto(title="Probe Item", price=Decimal("500"))
    fake_shopify.add_product(dto)
    product = await catalog_svc.upsert_product_projection(db_session, merchant_id=ctx_a.merchant_id, dto=dto)
    variant = product.variants[0]

    cart_result = await execute_tool(
        db_session, shopify=fake_shopify, razorpay=fake_razorpay, config=get_config(), ctx=ctx_a,
        tool_name="create_cart", raw_arguments={"lines": [{"variant_id": variant.id, "quantity": 1}]},
    )
    checkout_result = await execute_tool(
        db_session, shopify=fake_shopify, razorpay=fake_razorpay, config=get_config(), ctx=ctx_a,
        tool_name="create_checkout", raw_arguments={"cart_id": cart_result["cart_id"]},
    )
    checkout_id_a = checkout_result["checkout_id"]

    with pytest.raises(OwnershipError):
        await execute_tool(
            db_session, shopify=fake_shopify, razorpay=fake_razorpay, config=get_config(), ctx=ctx_b,
            tool_name="get_checkout", raw_arguments={"checkout_id": checkout_id_a},
        )


@pytest.mark.asyncio
async def test_cross_user_denial_is_audited_as_security_cross_user_denied(
    identity_factory, db_session, fake_shopify, fake_razorpay
):
    """The dispatch-layer OwnershipError denial must be recorded with the
    dedicated SECURITY_CROSS_USER_DENIED action (prompt.md s31/s56), not a
    generic TOOL_<NAME> failure event -- so the dashboard/audit trail can
    surface cross-user access attempts distinctly from ordinary tool errors."""
    from agent_commerce.audit import events as audit_events
    from agent_commerce.audit.ledger import list_for_user

    ctx_a = await identity_factory.build_context()
    ctx_b = await identity_factory.build_context()

    dto = make_product_dto(title="Probe Item", price=Decimal("500"))
    fake_shopify.add_product(dto)
    product = await catalog_svc.upsert_product_projection(db_session, merchant_id=ctx_a.merchant_id, dto=dto)
    variant = product.variants[0]

    cart_result = await execute_tool(
        db_session, shopify=fake_shopify, razorpay=fake_razorpay, config=get_config(), ctx=ctx_a,
        tool_name="create_cart", raw_arguments={"lines": [{"variant_id": variant.id, "quantity": 1}]},
    )
    cart_id_a = cart_result["cart_id"]

    with pytest.raises(OwnershipError):
        await execute_tool(
            db_session, shopify=fake_shopify, razorpay=fake_razorpay, config=get_config(), ctx=ctx_b,
            tool_name="get_cart", raw_arguments={"cart_id": cart_id_a},
        )

    events_b = await list_for_user(db_session, user_id=ctx_b.user_id)
    denied = [e for e in events_b if e.action == audit_events.SECURITY_CROSS_USER_DENIED]
    assert len(denied) == 1
    assert denied[0].result == "denied"
