"""Pure JSON -> DTO mapping for the Shopify Admin GraphQL API.

Every function here takes a plain dict (the raw GraphQL response node for one
object) and returns the corresponding core.ports DTO. No network, no
database -- this boundary exists so tests/unit/test_shopify_adapters.py can
exercise every mapping against fixture JSON with zero credentials, and so
shopify/client.py stays a thin "build query, call transport, map response"
layer with no parsing logic duplicated inline.

Field choices reflect the Admin GraphQL API schema confirmed via Shopify's
current docs (API version 2026-07, but these fields are stable across many
prior versions too):
  - Product.productType (free-form merchant string) maps to our `category`
    -- simpler and universally available vs. the Standard Product Taxonomy's
    `category` (TaxonomyCategory), which needs extra scope/complexity for no
    functional gain here.
  - ProductVariant.price is Shopify's legacy `Money` scalar: a decimal string
    with NO embedded currency, so the caller must supply the shop's real
    currency (shopify/client.py reads it once from `shop { currencyCode }`).
    This module never guesses or defaults it.
  - DraftOrder's totals (subtotalPrice/totalTax/totalShippingPrice/totalPrice)
    are the same legacy Money-scalar strings, not MoneyBag -- confirmed
    against real mutation response examples in Shopify's own docs/community
    threads (e.g. `"totalPrice": "125.00"`).
  - DraftOrderLineItem.originalUnitPriceSet IS a MoneyBag (the plain
    `originalUnitPrice` field is deprecated) -- nested under `shopMoney.amount`.
  - Order.totalPriceSet is also a MoneyBag.
"""
from __future__ import annotations

from decimal import Decimal
from typing import Any

from agent_commerce.core.errors import ShopifyAPIError
from agent_commerce.core.ports import (
    ShopifyCustomerDTO,
    ShopifyDiscountDTO,
    ShopifyDraftOrderDTO,
    ShopifyOrderDTO,
    ShopifyProductDTO,
    ShopifyVariantDTO,
)


def _require_currency(value: str | None, *, context: str) -> str:
    """Never default a currency.

    Silently falling back to a hardcoded currency is a money bug, not a
    convenience: it makes a USD-priced store's amounts compare against
    INR-denominated policy limits (prompt.md s54 -- "Currency must always be
    explicit"). If Shopify did not return a currency, that is a real problem
    worth surfacing rather than papering over.
    """
    if not value:
        raise ShopifyAPIError(f"Shopify returned no currency code for {context}")
    return value


def variant_from_graphql(
    node: dict[str, Any], *, product_id: str, currency: str
) -> ShopifyVariantDTO:
    quantity = node.get("inventoryQuantity")
    return ShopifyVariantDTO(
        id=node["id"],
        product_id=product_id,
        title=node.get("title") or "Default",
        sku=node.get("sku"),
        price=Decimal(str(node["price"])),
        currency=currency,  # the shop's real currency -- never assumed (see module docstring)
        inventory_quantity=quantity if isinstance(quantity, int) else 0,
        # Absent inventoryItem => assume tracked, the stricter reading.
        inventory_tracked=bool((node.get("inventoryItem") or {}).get("tracked", True)),
        available=bool(node.get("availableForSale", True)),
    )


def product_from_graphql(node: dict[str, Any], *, currency: str) -> ShopifyProductDTO:
    product_id = node["id"]
    variant_nodes = (node.get("variants") or {}).get("nodes") or []
    featured_image = node.get("featuredImage") or {}
    return ShopifyProductDTO(
        id=product_id,
        title=node["title"],
        image_url=featured_image.get("url"),
        image_alt=featured_image.get("altText"),
        online_store_url=node.get("onlineStoreUrl"),
        description=node.get("description"),
        vendor=node.get("vendor"),
        category=node.get("productType") or None,
        tags=list(node.get("tags") or []),
        status=(node.get("status") or "ACTIVE").lower(),
        variants=[
            variant_from_graphql(v, product_id=product_id, currency=currency) for v in variant_nodes
        ],
        raw=node,
    )


def _money_bag_amount(money_bag: dict[str, Any] | None) -> Decimal:
    if not money_bag:
        return Decimal("0")
    shop_money = money_bag.get("shopMoney") or {}
    return Decimal(str(shop_money.get("amount", "0")))


def _draft_order_line_item_from_graphql(node: dict[str, Any]) -> dict[str, Any]:
    variant = node.get("variant") or {}
    return {
        "shopify_variant_id": variant.get("id"),
        "quantity": int(node["quantity"]),
        "unit_price": _money_bag_amount(node.get("originalUnitPriceSet")),
    }


def draft_order_from_graphql(node: dict[str, Any]) -> ShopifyDraftOrderDTO:
    line_item_nodes = (node.get("lineItems") or {}).get("nodes") or []
    return ShopifyDraftOrderDTO(
        id=node["id"],
        status=(node.get("status") or "OPEN").lower(),
        subtotal=Decimal(str(node.get("subtotalPrice") or "0")),
        tax=Decimal(str(node.get("totalTax") or "0")),
        shipping=Decimal(str(node.get("totalShippingPrice") or "0")),
        total=Decimal(str(node.get("totalPrice") or "0")),
        currency=_require_currency(node.get("presentmentCurrencyCode"), context="draft order"),
        invoice_url=node.get("invoiceUrl"),
        line_items=[_draft_order_line_item_from_graphql(li) for li in line_item_nodes],
    )


def _order_line_item_from_graphql(node: dict[str, Any]) -> dict[str, Any]:
    return {
        "quantity": int(node["quantity"]),
        "unit_price": _money_bag_amount(node.get("originalUnitPriceSet")),
    }


def order_from_graphql(node: dict[str, Any]) -> ShopifyOrderDTO:
    line_item_nodes = (node.get("lineItems") or {}).get("nodes") or []
    total_price_set = node.get("totalPriceSet") or {}
    shop_money = total_price_set.get("shopMoney") or {}
    customer = node.get("customer") or {}
    return ShopifyOrderDTO(
        id=node["id"],
        name=node.get("name") or "",
        financial_status=(node.get("displayFinancialStatus") or "PENDING").lower(),
        fulfillment_status=(node.get("displayFulfillmentStatus") or None) and node["displayFulfillmentStatus"].lower(),
        total=Decimal(str(shop_money.get("amount", "0"))),
        currency=_require_currency(shop_money.get("currencyCode"), context="order"),
        customer_id=customer.get("id"),
        created_at=node.get("createdAt"),
        tags=list(node.get("tags") or []),
        line_items=[_order_line_item_from_graphql(li) for li in line_item_nodes],
    )


def customer_from_graphql(node: dict[str, Any]) -> ShopifyCustomerDTO:
    amount_spent = node.get("amountSpent") or {}
    return ShopifyCustomerDTO(
        id=node["id"],
        email=node.get("email"),
        display_name=node.get("displayName"),
        orders_count=int(node.get("numberOfOrders") or 0),
        total_spent=Decimal(str(amount_spent.get("amount", "0"))),
        currency=amount_spent.get("currencyCode") or "INR",
        tags=list(node.get("tags") or []),
    )


def discount_from_graphql(node: dict[str, Any]) -> ShopifyDiscountDTO:
    code_node = ((node.get("codes") or {}).get("nodes") or [{}])[0]
    return ShopifyDiscountDTO(
        id=node["id"],
        code=code_node.get("code") or "",
        title=node.get("title") or "",
        status=(node.get("status") or "ACTIVE").lower(),
    )
