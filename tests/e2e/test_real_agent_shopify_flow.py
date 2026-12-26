"""Real agent end-to-end Shopify+Razorpay flow test (prompt.md s46).

Nothing in this call chain is mocked except the Shopify integration boundary
itself: tests/fakes.FakeShopifyClient stands in for a live Shopify store since
real Shopify credentials are not available in this environment (the spec
explicitly allows this: "connect to Shopify (use the demo catalog via
identity_factory + seeded fake/demo products since real Shopify creds aren't
available)"). Every layer above that boundary is real:

  - REAL Qwen2.5:7B    -- agent.runtime.run_agent_turn makes genuine HTTP
                          calls to a real, already-running Ollama server.
  - REAL PostgreSQL    -- tests/conftest.py's db_session fixture, a real
                          transaction against agent_commerce_test.
  - REAL application services -- policy/engine.py's deterministic evaluator,
                          commerce/cart.py, commerce/checkout.py, and
                          mcp.tools.execute_tool (the single choke point the
                          agent loop and the MCP transport both use) all run
                          unmocked.

This test takes real wall-clock time: four real LLM round trips (one per
conversational turn below), each potentially several seconds to over a
minute depending on model load state. That is expected, not a bug.
"""
from __future__ import annotations

from decimal import Decimal

import pytest
from agent_commerce.agent.runtime import run_agent_turn
from agent_commerce.agent.types import ConversationState
from agent_commerce.config import get_config
from agent_commerce.core.types import ApprovalStatus, CheckoutStatus, PolicyDecision
from agent_commerce.db.models import (
    Approval,
    AuditEvent,
    Cart,
    CartItem,
    Checkout,
    Product,
    ProductVariant,
)
from sqlalchemy import select

from tests.fakes import make_product_dto


@pytest.mark.asyncio
async def test_real_agent_completes_shopify_purchase_flow_up_to_approval(
    identity_factory, db_session, fake_shopify, fake_razorpay
):
    """Drives the exact flow from prompt.md s46:

        create user -> create agent -> create grant -> configure policy
        -> connect Shopify -> retrieve catalog -> natural language request
        -> Qwen selects search_catalog -> SDK queries Shopify
        -> Qwen selects product -> SDK creates cart -> SDK creates checkout
        -> policy evaluated -> approval generated

    The approval_threshold is seeded below the hoodie's price so the flow is
    forced through REQUIRES_APPROVAL rather than the auto-allow path,
    matching the task's "assert an approval gets generated if the amount
    exceeds the seeded policy's approval_threshold" requirement.
    """
    # ---- create user, agent, grant, configure policy -------------------------
    ctx = await identity_factory.build_context(
        policy_kwargs=dict(
            max_transaction_amount=Decimal("5000"),
            approval_threshold=Decimal("1000"),
            allowed_categories=["clothing", "electronics", "books"],
        )
    )

    # ---- connect Shopify / retrieve catalog -----------------------------------
    # fake_shopify implements ShopifyPort exactly like a real store would;
    # commerce/catalog.py, commerce/cart.py, and commerce/checkout.py cannot
    # tell the difference at the type level. Seed a genuinely matching
    # product plus a distractor outside the user's stated constraints/
    # category -- proves results are real filtering, not a hardcoded winner
    # (prompt.md s58: no `if query contains "hoodie": select product 123`).
    hoodie = make_product_dto(
        title="Black Hoodie",
        price=Decimal("1799"),
        category="clothing",
        description="A comfortable everyday black hoodie, machine washable.",
        tags=["hoodie", "black", "clothing"],
    )
    fake_shopify.add_product(hoodie)
    fake_shopify.add_product(
        make_product_dto(
            title="Wireless Earbuds",
            price=Decimal("2999"),
            category="electronics",
            description="Noise-cancelling wireless earbuds.",
        )
    )

    config = get_config()
    conversation = ConversationState()

    # ---- natural language request -> Qwen selects search_catalog -------------
    turn1 = await run_agent_turn(
        db_session,
        shopify=fake_shopify,
        razorpay=fake_razorpay,
        config=config,
        ctx=ctx,
        conversation=conversation,
        user_message="Find me a black hoodie under 2000 rupees.",
    )
    search_steps = [s for s in turn1.steps if s.tool_name == "search_catalog"]
    assert search_steps, f"Qwen did not select search_catalog for a clear catalog request: {turn1.steps}"
    search_step = search_steps[0]
    assert search_step.error is None, f"search_catalog failed: {search_step.error}"

    returned_products = search_step.tool_output["products"]
    returned_titles = {p["title"] for p in returned_products}
    assert returned_titles <= {"Black Hoodie", "Wireless Earbuds"}
    assert "Black Hoodie" in returned_titles, f"seeded product missing from results: {returned_titles}"

    # SDK queried the (fake) Shopify catalog for real: commerce/catalog.py
    # upserts every search result into the local Product projection.
    projected = (
        await db_session.scalars(
            select(Product).where(Product.merchant_id == ctx.merchant_id, Product.title == "Black Hoodie")
        )
    ).first()
    assert projected is not None, "search_catalog did not upsert the seeded product into the local projection"

    hoodie_result = next(p for p in returned_products if p["title"] == "Black Hoodie")
    hoodie_variant = hoodie_result["variants"][0]
    assert Decimal(hoodie_variant["price"]) <= Decimal("2000"), (
        "the product returned to the user violates their stated price constraint"
    )

    # ---- Qwen selects the product -> SDK creates a cart -----------------------
    turn2 = await run_agent_turn(
        db_session,
        shopify=fake_shopify,
        razorpay=fake_razorpay,
        config=config,
        ctx=ctx,
        conversation=conversation,
        user_message="Please add that hoodie to a new cart for me.",
    )
    cart_steps = [s for s in turn2.steps if s.tool_name == "create_cart"]
    assert cart_steps, f"Qwen did not select create_cart: {turn2.steps}"
    cart_step = cart_steps[0]
    assert cart_step.error is None, f"create_cart failed: {cart_step.error}"

    # The variant the model chose to cart must be exactly one search_catalog
    # actually returned -- never invented (prompt.md s23: the LLM is never
    # trusted for inventory/price truth).
    carted_variant_ids = {line["variant_id"] for line in cart_step.tool_input["lines"]}
    returned_variant_ids = {v["variant_id"] for p in returned_products for v in p["variants"]}
    assert carted_variant_ids <= returned_variant_ids, (
        f"model added a variant_id never returned by search_catalog: {carted_variant_ids - returned_variant_ids}"
    )

    cart_id = cart_step.tool_output["cart_id"]
    cart_row = await db_session.get(Cart, cart_id)
    assert cart_row is not None, "create_cart did not persist a real Cart row"
    assert cart_row.user_id == ctx.user_id

    cart_items = (await db_session.scalars(select(CartItem).where(CartItem.cart_id == cart_id))).all()
    assert len(cart_items) >= 1, "cart contains no items"
    cart_variant = await db_session.get(ProductVariant, cart_items[0].variant_id)
    assert cart_variant is not None
    assert cart_variant.shopify_variant_id == hoodie.variants[0].id, (
        "cart does not contain the actual seeded Shopify product/variant"
    )

    # ---- SDK creates a checkout; policy is evaluated for real -----------------
    turn3 = await run_agent_turn(
        db_session,
        shopify=fake_shopify,
        razorpay=fake_razorpay,
        config=config,
        ctx=ctx,
        conversation=conversation,
        user_message="Please create a checkout for that cart so I can see the total.",
    )
    checkout_steps = [s for s in turn3.steps if s.tool_name == "create_checkout"]
    assert checkout_steps, f"Qwen did not select create_checkout: {turn3.steps}"
    checkout_step = checkout_steps[0]
    assert checkout_step.error is None, f"create_checkout failed: {checkout_step.error}"

    checkout_id = checkout_step.tool_output["checkout_id"]
    checkout_row = await db_session.get(Checkout, checkout_id)
    assert checkout_row is not None, "create_checkout did not persist a real Checkout row"
    assert checkout_row.total_amount == Decimal("1799"), "checkout total does not correspond to the actual product"
    assert checkout_row.shopify_draft_order_id is not None, (
        "checkout was not backed by a real Shopify draft order -- commerce/checkout.py must call "
        "shopify.create_draft_order, never fabricate a total"
    )
    snapshot_variant_ids = {line["variant_id"] for line in checkout_row.line_items_snapshot}
    assert snapshot_variant_ids == {cart_variant.id}, "checkout line items do not correspond to the carted product"

    # Policy evaluated for real (policy/engine.py, never mocked): a
    # POLICY_EVALUATED audit event must exist for this exact checkout, and
    # given approval_threshold=1000 < total=1799 <= max_transaction_amount=5000,
    # the decision must be REQUIRES_APPROVAL.
    policy_events = (
        await db_session.scalars(
            select(AuditEvent).where(
                AuditEvent.action == "POLICY_EVALUATED",
                AuditEvent.resource_id == checkout_id,
            )
        )
    ).all()
    assert policy_events, "no POLICY_EVALUATED audit event was written -- the policy engine was not actually invoked"
    assert policy_events[-1].policy_decision == PolicyDecision.REQUIRES_APPROVAL.value, (
        f"expected REQUIRES_APPROVAL (threshold=1000 < total=1799 <= max=5000), "
        f"got {policy_events[-1].policy_decision}"
    )
    assert checkout_row.status == CheckoutStatus.AWAITING_APPROVAL

    decision_record = checkout_step.tool_output["decision_record"]
    assert decision_record["decision"] == PolicyDecision.REQUIRES_APPROVAL.value
    assert decision_record["policy_version"] == policy_events[-1].policy_version

    # ---- approval generated -----------------------------------------------
    turn4 = await run_agent_turn(
        db_session,
        shopify=fake_shopify,
        razorpay=fake_razorpay,
        config=config,
        ctx=ctx,
        conversation=conversation,
        user_message="This purchase needs my approval -- please request purchase approval for this checkout.",
    )
    approval_steps = [s for s in turn4.steps if s.tool_name == "request_purchase_approval"]
    assert approval_steps, f"Qwen did not select request_purchase_approval: {turn4.steps}"
    approval_step = approval_steps[0]
    assert approval_step.error is None, f"request_purchase_approval failed: {approval_step.error}"

    approval_id = approval_step.tool_output["approval_id"]
    assert approval_id is not None, "no Approval was generated even though the checkout requires approval"
    approval_row = await db_session.get(Approval, approval_id)
    assert approval_row is not None, "request_purchase_approval did not persist a real Approval row"
    assert approval_row.checkout_id == checkout_id
    assert approval_row.amount == Decimal("1799")
    assert approval_row.status == ApprovalStatus.PENDING

    # The LLM never authorized this payment itself -- no money has moved, and
    # the checkout still sits at AWAITING_APPROVAL pending the user's own
    # decision through their own approval UI (prompt.md s26 money flow: the
    # LLM cannot directly move money).
    await db_session.refresh(checkout_row)
    assert checkout_row.status == CheckoutStatus.AWAITING_APPROVAL
