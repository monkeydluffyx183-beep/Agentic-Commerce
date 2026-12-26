"""In-memory fakes implementing ShopifyPort/RazorpayPort for tests that must not
hit real network/credentials: unit, mcp, security, and the offline half of
shopify/razorpay integration tests.

These are intentionally simple and dynamic (no hardcoded winning product --
prompt.md s58): seed whatever products/variants a test needs via `add_product`,
and search/get just filter/return from that seeded set. No test in this repo
should special-case a product name to make an assertion pass.
"""
from __future__ import annotations

import uuid
from dataclasses import dataclass
from decimal import Decimal

from agent_commerce.core.ports import (
    RazorpayOrderDTO,
    RazorpayPaymentDTO,
    ShopifyCustomerDTO,
    ShopifyDiscountDTO,
    ShopifyDraftOrderDTO,
    ShopifyOrderDTO,
    ShopifyProductDTO,
    ShopifyVariantDTO,
)


class FakeShopifyClient:
    def __init__(self) -> None:
        self._products: dict[str, ShopifyProductDTO] = {}
        self._draft_orders: dict[str, ShopifyDraftOrderDTO] = {}
        self._orders: dict[str, ShopifyOrderDTO] = {}
        self._webhook_secret = "test-shopify-webhook-secret"
        self.created_customers: list[dict] = []
        # Lets a test exercise the "Shopify refused" path (the live store's
        # current state: no write_customers scope, no protected-data approval).
        self.fail_create_customer = False
        # Live price overrides applied on next get_draft_order/refresh, keyed by
        # variant id -- lets a test simulate a price change after approval.
        self._price_overrides: dict[str, Decimal] = {}
        self._history_orders: list[ShopifyOrderDTO] = []
        self._customers: list[ShopifyCustomerDTO] = []
        self.created_discounts: list[ShopifyDiscountDTO] = []
        self.fail_create_discount = False
        self.fail_deactivate_discount = False
        self.deactivated_discount_ids: list[str] = []

    def add_product(self, dto: ShopifyProductDTO) -> None:
        self._products[dto.id] = dto

    def set_variant_price(self, variant_id: str, new_price: Decimal) -> None:
        self._price_overrides[variant_id] = new_price

    async def search_products(self, *, query: str | None = None, category: str | None = None, limit: int = 20):
        results = list(self._products.values())
        if query:
            q = query.lower()
            results = [p for p in results if q in p.title.lower() or q in (p.description or "").lower()]
        if category:
            results = [p for p in results if p.category == category]
        return results[:limit]

    async def get_product(self, product_id: str):
        return self._products.get(product_id)

    async def get_inventory(self, variant_id: str) -> int | None:
        for product in self._products.values():
            for variant in product.variants:
                if variant.id == variant_id:
                    return variant.inventory_quantity
        return None

    def _find_variant(self, variant_id: str) -> ShopifyVariantDTO | None:
        for product in self._products.values():
            for variant in product.variants:
                if variant.id == variant_id:
                    return variant
        return None

    async def create_draft_order(self, *, lines: list[tuple[str, int]], currency: str) -> ShopifyDraftOrderDTO:
        draft_id = f"gid://shopify/DraftOrder/{uuid.uuid4().hex}"
        line_items = []
        subtotal = Decimal("0")
        for variant_id, qty in lines:
            variant = self._find_variant(variant_id)
            price = self._price_overrides.get(variant_id, variant.price if variant else Decimal("0"))
            line_items.append({"shopify_variant_id": variant_id, "quantity": qty, "unit_price": price})
            subtotal += price * qty
        tax = Decimal("0")
        shipping = Decimal("0")
        total = subtotal + tax + shipping
        draft = ShopifyDraftOrderDTO(
            id=draft_id, status="open", subtotal=subtotal, tax=tax, shipping=shipping, total=total,
            currency=currency, invoice_url=f"https://fake-shop.myshopify.com/draft/{draft_id}", line_items=line_items,
        )
        self._draft_orders[draft_id] = draft
        return draft

    async def get_draft_order(self, draft_order_id: str) -> ShopifyDraftOrderDTO | None:
        existing = self._draft_orders.get(draft_order_id)
        if existing is None:
            return None
        # Re-price line items from any overrides applied since creation, exactly
        # as a real Shopify draft order recomputes from live variant prices.
        line_items = []
        subtotal = Decimal("0")
        for line in existing.line_items:
            variant_id = line["shopify_variant_id"]
            price = self._price_overrides.get(variant_id, line["unit_price"])
            line_items.append({**line, "unit_price": price})
            subtotal += price * line["quantity"]
        total = subtotal + existing.tax + existing.shipping
        refreshed = ShopifyDraftOrderDTO(
            id=existing.id, status=existing.status, subtotal=subtotal, tax=existing.tax,
            shipping=existing.shipping, total=total, currency=existing.currency,
            invoice_url=existing.invoice_url, line_items=line_items,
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
        if self.fail_create_customer:
            from agent_commerce.core.errors import ShopifyProtectedDataError

            raise ShopifyProtectedDataError("test: customer creation not approved")
        cid = f"gid://shopify/Customer/{uuid.uuid4().hex[:12]}"
        self.created_customers.append({"id": cid, "email": email, "display_name": display_name})
        return cid

    def verify_webhook(self, body: bytes, hmac_header: str) -> bool:
        from agent_commerce.security.signatures import verify_hmac_sha256_base64

        return verify_hmac_sha256_base64(self._webhook_secret, body, hmac_header)

    # -- growth/analytics test helpers -------------------------------------

    def add_history_order(self, order: ShopifyOrderDTO) -> None:
        self._history_orders.append(order)

    def add_customer(self, customer: ShopifyCustomerDTO) -> None:
        self._customers.append(customer)

    async def list_orders(self, *, since: str | None = None, limit: int = 100) -> list[ShopifyOrderDTO]:
        orders = self._history_orders
        if since:
            orders = [o for o in orders if (o.created_at or "") >= since]
        return sorted(orders, key=lambda o: o.created_at or "", reverse=True)[:limit]

    async def list_customers(self, *, limit: int = 100) -> list[ShopifyCustomerDTO]:
        return sorted(self._customers, key=lambda c: c.total_spent, reverse=True)[:limit]

    async def create_discount_code(
        self, *, title: str, code: str, percentage: Decimal, customer_ids: list[str] | None = None
    ) -> ShopifyDiscountDTO:
        if self.fail_create_discount:
            from agent_commerce.core.errors import ShopifyAPIError

            raise ShopifyAPIError("test: discount creation failed as configured")
        discount = ShopifyDiscountDTO(
            id=f"gid://shopify/DiscountCodeNode/{uuid.uuid4().hex}", code=code, title=title, status="active"
        )
        self.created_discounts.append(discount)
        return discount

    async def seed_synthetic_orders(self, *, count: int, tag: str = "acs-synthetic") -> list[ShopifyOrderDTO]:
        # Mirrors the real client (shopify/client.py:seed_synthetic_orders),
        # which also seeds synthetic customers alongside the orders -- a
        # cleanup test asserting customers_deleted > 0 needs this fake to
        # actually create some, not just orders.
        await self.seed_synthetic_customers(count=max(1, count // 3), tag=tag)
        created = []
        for _ in range(count):
            order = ShopifyOrderDTO(
                id=f"gid://shopify/Order/{uuid.uuid4().hex}",
                name=f"#{uuid.uuid4().hex[:6].upper()}",
                financial_status="paid",
                total=Decimal("500"),
                currency="INR",
                tags=[tag],
            )
            self._history_orders.append(order)
            created.append(order)
        return created

    async def seed_synthetic_customers(self, *, count: int, tag: str = "acs-synthetic") -> list[ShopifyCustomerDTO]:
        created = []
        for _ in range(count):
            customer = ShopifyCustomerDTO(
                id=f"gid://shopify/Customer/{uuid.uuid4().hex}", tags=[tag]
            )
            self._customers.append(customer)
            created.append(customer)
        return created

    async def deactivate_discount_code(self, discount_id: str) -> ShopifyDiscountDTO:
        if self.fail_deactivate_discount:
            from agent_commerce.core.errors import ShopifyAPIError

            raise ShopifyAPIError("test: discount deactivation failed as configured")
        for i, d in enumerate(self.created_discounts):
            if d.id == discount_id:
                deactivated = ShopifyDiscountDTO(id=d.id, code=d.code, title=d.title, status="expired")
                self.created_discounts[i] = deactivated
                self.deactivated_discount_ids.append(discount_id)
                return deactivated
        raise KeyError(discount_id)

    async def delete_synthetic_data(self, *, tag: str = "acs-synthetic") -> dict:
        orders_before = len(self._history_orders)
        customers_before = len(self._customers)
        self._history_orders = [o for o in self._history_orders if tag not in o.tags]
        self._customers = [c for c in self._customers if tag not in c.tags]
        return {
            "orders_deleted": orders_before - len(self._history_orders),
            "customers_deleted": customers_before - len(self._customers),
        }


@dataclass
class _FakeRazorpayOrderState:
    order: RazorpayOrderDTO
    payment: RazorpayPaymentDTO | None = None


class FakeRazorpayClient:
    """Simulates Razorpay test-mode behavior deterministically: `fail_next_payment`
    lets a test trigger the s29 failure scenario without real network flakiness."""

    def __init__(self) -> None:
        self._orders: dict[str, _FakeRazorpayOrderState] = {}
        self.webhook_secret = "test-razorpay-webhook-secret"
        self.fail_next_payment = False

    async def create_order(self, *, amount_minor_units: int, currency: str, receipt: str, notes: dict[str, str]) -> RazorpayOrderDTO:
        order_id = f"order_{uuid.uuid4().hex[:14]}"
        order = RazorpayOrderDTO(id=order_id, amount_minor_units=amount_minor_units, currency=currency, status="created", receipt=receipt)
        self._orders[order_id] = _FakeRazorpayOrderState(order=order)
        return order

    async def fetch_order(self, order_id: str) -> RazorpayOrderDTO:
        return self._orders[order_id].order

    async def simulate_payment(self, order_id: str, *, should_fail: bool | None = None) -> RazorpayPaymentDTO:
        """Test helper (not part of RazorpayPort): stands in for a customer
        completing checkout in Razorpay's hosted flow."""
        state = self._orders[order_id]
        fail = self.fail_next_payment if should_fail is None else should_fail
        payment_id = f"pay_{uuid.uuid4().hex[:14]}"
        if fail:
            payment = RazorpayPaymentDTO(
                id=payment_id, order_id=order_id, status="failed", amount_minor_units=state.order.amount_minor_units,
                currency=state.order.currency, method="card", error_code="BAD_REQUEST_ERROR",
                error_description="Payment failed as configured by test",
            )
        else:
            payment = RazorpayPaymentDTO(
                id=payment_id, order_id=order_id, status="captured", amount_minor_units=state.order.amount_minor_units,
                currency=state.order.currency, method="card",
            )
        state.payment = payment
        return payment

    async def fetch_payment(self, payment_id: str) -> RazorpayPaymentDTO:
        for state in self._orders.values():
            if state.payment and state.payment.id == payment_id:
                return state.payment
        raise KeyError(payment_id)

    async def fetch_payments_for_order(self, order_id: str) -> list[RazorpayPaymentDTO]:
        state = self._orders.get(order_id)
        if state is None or state.payment is None:
            return []
        return [state.payment]

    def verify_payment_signature(self, *, order_id: str, payment_id: str, signature: str) -> bool:
        from agent_commerce.security.signatures import verify_hmac_sha256_hex

        expected_payload = f"{order_id}|{payment_id}".encode()
        return verify_hmac_sha256_hex(self.webhook_secret, expected_payload, signature)

    def verify_webhook_signature(self, *, body: bytes, signature: str) -> bool:
        from agent_commerce.security.signatures import verify_hmac_sha256_hex

        return verify_hmac_sha256_hex(self.webhook_secret, body, signature)


def make_product_dto(
    *,
    title: str,
    price: Decimal,
    category: str = "clothing",
    description: str = "",
    inventory_quantity: int = 10,
    currency: str = "INR",
    vendor: str = "Test Vendor",
    tags: list[str] | None = None,
) -> ShopifyProductDTO:
    product_id = f"gid://shopify/Product/{uuid.uuid4().hex}"
    variant_id = f"gid://shopify/ProductVariant/{uuid.uuid4().hex}"
    return ShopifyProductDTO(
        id=product_id,
        title=title,
        description=description,
        vendor=vendor,
        category=category,
        tags=tags or [],
        status="active",
        variants=[
            ShopifyVariantDTO(
                id=variant_id,
                product_id=product_id,
                title="Default",
                sku=f"SKU-{uuid.uuid4().hex[:8]}",
                price=price,
                currency=currency,
                inventory_quantity=inventory_quantity,
                available=inventory_quantity > 0,
            )
        ],
        raw={},
    )
