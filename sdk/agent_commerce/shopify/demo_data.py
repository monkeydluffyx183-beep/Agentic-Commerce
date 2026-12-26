"""Dynamic demo catalog generator -- used ONLY when no real Shopify credentials
are configured (config.shopify.is_configured is False), so the first vertical
slice and the demo flow (prompt.md s59) are runnable before real Shopify
credentials are provided, without ever faking the *integration boundary*.

This module must never hardcode a specific winning product or special-case a
query string (prompt.md s58: "Do NOT implement: if query contains 'hoodie':
select product 123"). Every product is generated from Faker at process start
with randomized attributes; search/filter logic is the exact same trusted code
path (commerce/catalog.py) a real Shopify-backed run uses -- only the data
source differs. DemoShopifyClient satisfies ShopifyPort so callers cannot tell
the difference at the type level; shopify/client.py (the real Admin API
client) is unaffected and is used automatically once SHOPIFY_SHOP_DOMAIN and
SHOPIFY_ACCESS_TOKEN are set (see api/app/deps.py:get_shopify_port).
"""
from __future__ import annotations

import random
import uuid
from decimal import Decimal

from faker import Faker

from datetime import datetime, timedelta, timezone

from agent_commerce.core.ports import (
    ShopifyCustomerDTO,
    ShopifyDiscountDTO,
    ShopifyDraftOrderDTO,
    ShopifyOrderDTO,
    ShopifyProductDTO,
    ShopifyVariantDTO,
)

_CATEGORIES = ["electronics", "clothing", "books", "home", "sports"]

_ADJECTIVES = {
    "clothing": ["Black", "Navy", "Grey", "Olive", "Charcoal", "White", "Maroon"],
    "electronics": ["Wireless", "Portable", "Compact", "Smart", "Pro", "Lite"],
    "books": ["Illustrated", "Annotated", "Pocket", "Deluxe", "Collector's"],
    "home": ["Ceramic", "Bamboo", "Minimalist", "Rustic", "Modern"],
    "sports": ["Pro", "Trail", "Endurance", "Lightweight", "All-Weather"],
}

_NOUNS = {
    "clothing": ["Hoodie", "T-Shirt", "Jacket", "Joggers", "Sneakers", "Cap", "Sweater"],
    "electronics": ["Earbuds", "Speaker", "Charger", "Power Bank", "Mouse", "Keyboard"],
    "books": ["Novel", "Notebook", "Journal", "Cookbook", "Planner"],
    "home": ["Mug", "Lamp", "Planter", "Cushion", "Candle"],
    "sports": ["Water Bottle", "Yoga Mat", "Running Shoes", "Gym Bag", "Resistance Band"],
}


def _random_product(faker: Faker) -> ShopifyProductDTO:
    category = random.choice(_CATEGORIES)
    adjective = random.choice(_ADJECTIVES[category])
    noun = random.choice(_NOUNS[category])
    title = f"{adjective} {noun}"
    price = Decimal(str(random.choice([399, 599, 799, 999, 1299, 1499, 1799, 1999, 2499, 2999, 4999, 5999])))
    inventory = random.randint(0, 50)
    product_id = f"gid://shopify/Product/{uuid.uuid4().hex}"
    variant_id = f"gid://shopify/ProductVariant/{uuid.uuid4().hex}"
    return ShopifyProductDTO(
        id=product_id,
        title=title,
        description=faker.paragraph(nb_sentences=3),
        vendor=faker.company(),
        category=category,
        tags=[category, adjective.lower(), noun.lower()],
        status="active",
        # Deterministic placeholder art keyed to the title, so demo mode
        # exercises the same image-rendering path as a real store.
        image_url=f"https://placehold.co/600x600/e4e4e7/52525b?text={title.replace(' ', '+')}",
        image_alt=title,
        online_store_url=None,
        variants=[
            ShopifyVariantDTO(
                id=variant_id,
                product_id=product_id,
                title="Default",
                sku=f"DEMO-{uuid.uuid4().hex[:8].upper()}",
                price=price,
                currency="INR",
                inventory_quantity=inventory,
                inventory_tracked=True,
                available=inventory > 0,
            )
        ],
        raw={"demo": True},
    )


class DemoShopifyClient:
    """Implements ShopifyPort against an in-memory, Faker-generated catalog.
    Seeded once per process (or via scripts/seed_demo.py's --count) -- never
    regenerated per-request, so product/variant ids stay stable within a run."""

    def __init__(self, *, product_count: int = 40, seed: int | None = None) -> None:
        faker = Faker()
        if seed is not None:
            Faker.seed(seed)
            random.seed(seed)
        self._products: dict[str, ShopifyProductDTO] = {
            p.id: p for p in (_random_product(faker) for _ in range(product_count))
        }
        self._draft_orders: dict[str, ShopifyDraftOrderDTO] = {}
        self._orders: dict[str, ShopifyOrderDTO] = {}
        self._customers: dict[str, ShopifyCustomerDTO] = {}
        self._discounts: dict[str, ShopifyDiscountDTO] = {}

    def _find_variant(self, variant_id: str) -> ShopifyVariantDTO | None:
        for product in self._products.values():
            for variant in product.variants:
                if variant.id == variant_id:
                    return variant
        return None

    async def search_products(
        self, *, query: str | None = None, category: str | None = None, limit: int = 20
    ) -> list[ShopifyProductDTO]:
        results = list(self._products.values())
        if query:
            q = query.lower()
            results = [
                p
                for p in results
                if q in p.title.lower() or any(q in tag for tag in p.tags) or q in (p.description or "").lower()
            ]
        if category:
            results = [p for p in results if p.category == category]
        return results[:limit]

    async def get_product(self, product_id: str) -> ShopifyProductDTO | None:
        return self._products.get(product_id)

    async def get_inventory(self, variant_id: str) -> int | None:
        variant = self._find_variant(variant_id)
        return variant.inventory_quantity if variant else None

    async def create_draft_order(self, *, lines: list[tuple[str, int]], currency: str) -> ShopifyDraftOrderDTO:
        draft_id = f"gid://shopify/DraftOrder/{uuid.uuid4().hex}"
        line_items = []
        subtotal = Decimal("0")
        for variant_id, qty in lines:
            variant = self._find_variant(variant_id)
            price = variant.price if variant else Decimal("0")
            line_items.append({"shopify_variant_id": variant_id, "quantity": qty, "unit_price": price})
            subtotal += price * qty
        total = subtotal
        draft = ShopifyDraftOrderDTO(
            id=draft_id, status="open", subtotal=subtotal, tax=Decimal("0"), shipping=Decimal("0"),
            total=total, currency=currency, invoice_url=None, line_items=line_items,
        )
        self._draft_orders[draft_id] = draft
        return draft

    async def get_draft_order(self, draft_order_id: str) -> ShopifyDraftOrderDTO | None:
        existing = self._draft_orders.get(draft_order_id)
        if existing is None:
            return None
        line_items = []
        subtotal = Decimal("0")
        for line in existing.line_items:
            variant = self._find_variant(line["shopify_variant_id"])
            price = variant.price if variant else line["unit_price"]
            line_items.append({**line, "unit_price": price})
            subtotal += price * line["quantity"]
        refreshed = ShopifyDraftOrderDTO(
            id=existing.id, status=existing.status, subtotal=subtotal, tax=existing.tax,
            shipping=existing.shipping, total=subtotal + existing.tax + existing.shipping,
            currency=existing.currency, invoice_url=existing.invoice_url, line_items=line_items,
        )
        self._draft_orders[draft_order_id] = refreshed
        return refreshed

    async def complete_draft_order(self, draft_order_id: str) -> ShopifyOrderDTO:
        draft = self._draft_orders[draft_order_id]
        order_id = f"gid://shopify/Order/{uuid.uuid4().hex}"
        order = ShopifyOrderDTO(
            id=order_id, name=f"#{uuid.uuid4().hex[:6].upper()}", financial_status="paid",
            fulfillment_status=None, total=draft.total, currency=draft.currency, line_items=draft.line_items,
        )
        self._orders[order_id] = order
        return order

    async def get_order(self, order_id: str) -> ShopifyOrderDTO | None:
        return self._orders.get(order_id)

    async def create_customer(self, *, email: str, display_name: str | None = None) -> str | None:
        """Demo mode has no real store to create a customer in. Returns None
        rather than a fabricated gid -- an invented Shopify id stored on a User
        row would be a lie the rest of the system might later trust."""
        return None

    def verify_webhook(self, body: bytes, hmac_header: str) -> bool:
        # Demo mode never receives real Shopify webhooks.
        return False

    async def list_orders(self, *, since: str | None = None, limit: int = 100) -> list[ShopifyOrderDTO]:
        orders = list(self._orders.values())
        if since:
            orders = [o for o in orders if (o.created_at or "") >= since]
        orders.sort(key=lambda o: o.created_at or "", reverse=True)
        return orders[:limit]

    async def list_customers(self, *, limit: int = 100) -> list[ShopifyCustomerDTO]:
        customers = sorted(self._customers.values(), key=lambda c: c.total_spent, reverse=True)
        return customers[:limit]

    async def create_discount_code(
        self,
        *,
        title: str,
        code: str,
        percentage,
        customer_ids: list[str] | None = None,
    ) -> ShopifyDiscountDTO:
        discount_id = f"gid://shopify/DiscountCodeNode/{uuid.uuid4().hex}"
        discount = ShopifyDiscountDTO(id=discount_id, code=code, title=title, status="active")
        self._discounts[discount_id] = discount
        return discount

    async def seed_synthetic_orders(
        self, *, count: int, tag: str = "acs-synthetic"
    ) -> list[ShopifyOrderDTO]:
        """Fabricates historical orders against synthetic (or existing) demo
        customers so growth analytics has something realistic to compute
        against. Every order carries `tag` in its `tags` list so a caller can
        tell seeded history apart from anything created by a real checkout."""
        created: list[ShopifyOrderDTO] = []
        customer_pool = list(self._customers.values())
        if not customer_pool:
            customer_pool = await self.seed_synthetic_customers(count=max(3, count // 3), tag=tag)
        for _ in range(count):
            customer = random.choice(customer_pool)
            product = random.choice(list(self._products.values()))
            variant = product.variants[0]
            qty = random.randint(1, 3)
            total = variant.price * qty
            order_id = f"gid://shopify/Order/{uuid.uuid4().hex}"
            days_ago = random.randint(0, 89)
            created_at = (datetime.now(timezone.utc) - timedelta(days=days_ago)).isoformat()
            order = ShopifyOrderDTO(
                id=order_id,
                name=f"#{uuid.uuid4().hex[:6].upper()}",
                financial_status="paid",
                fulfillment_status="fulfilled",
                total=total,
                currency="INR",
                customer_id=customer.id,
                created_at=created_at,
                tags=[tag],
                line_items=[
                    {"shopify_variant_id": variant.id, "quantity": qty, "unit_price": variant.price}
                ],
            )
            self._orders[order_id] = order
            existing = self._customers[customer.id]
            self._customers[customer.id] = ShopifyCustomerDTO(
                id=existing.id,
                email=existing.email,
                display_name=existing.display_name,
                orders_count=existing.orders_count + 1,
                total_spent=existing.total_spent + total,
                currency=existing.currency,
                tags=existing.tags,
            )
            created.append(order)
        return created

    async def seed_synthetic_customers(
        self, *, count: int, tag: str = "acs-synthetic"
    ) -> list[ShopifyCustomerDTO]:
        created: list[ShopifyCustomerDTO] = []
        faker = Faker()
        for _ in range(count):
            customer_id = f"gid://shopify/Customer/{uuid.uuid4().hex}"
            customer = ShopifyCustomerDTO(
                id=customer_id,
                email=faker.unique.email(),
                display_name=faker.name(),
                orders_count=0,
                total_spent=Decimal("0"),
                currency="INR",
                tags=[tag],
            )
            self._customers[customer_id] = customer
            created.append(customer)
        return created

    async def deactivate_discount_code(self, discount_id: str) -> ShopifyDiscountDTO:
        existing = self._discounts.get(discount_id)
        if existing is None:
            raise KeyError(discount_id)
        deactivated = ShopifyDiscountDTO(
            id=existing.id, code=existing.code, title=existing.title, status="expired"
        )
        self._discounts[discount_id] = deactivated
        return deactivated

    async def delete_synthetic_data(self, *, tag: str = "acs-synthetic") -> dict:
        order_ids = [oid for oid, o in self._orders.items() if tag in o.tags]
        for oid in order_ids:
            del self._orders[oid]
        customer_ids = [cid for cid, c in self._customers.items() if tag in c.tags]
        for cid in customer_ids:
            del self._customers[cid]
        return {"orders_deleted": len(order_ids), "customers_deleted": len(customer_ids)}
