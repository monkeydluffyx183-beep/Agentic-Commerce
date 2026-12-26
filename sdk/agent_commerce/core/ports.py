"""Integration-boundary contracts: Protocols + DTOs for Shopify and Razorpay.

Every other module (commerce/*, mcp/*, agent/*) depends on these Protocols, not
on the concrete `shopify.client.ShopifyClient` / `razorpay.client.RazorpayClient`
classes. This keeps the commerce orchestration layer testable without real
network credentials and lets shopify/ and razorpay/ be implemented independently
of commerce/.

DTOs are plain Pydantic models representing the *normalized* shape of data
coming back from each provider. Amounts are always Decimal; ids are always str.
"""
from __future__ import annotations

from decimal import Decimal
from typing import Protocol, runtime_checkable

from pydantic import BaseModel, ConfigDict


class ShopifyVariantDTO(BaseModel):
    model_config = ConfigDict(frozen=True)

    id: str
    product_id: str
    title: str
    sku: str | None = None
    price: Decimal
    currency: str = "INR"
    inventory_quantity: int = 0
    # Whether Shopify actually tracks inventory for this variant. When False,
    # `inventory_quantity` is meaningless (Shopify reports 0) and the item is
    # sellable without limit -- see policy/engine.py for why this matters.
    inventory_tracked: bool = True
    available: bool = True


class ShopifyProductDTO(BaseModel):
    model_config = ConfigDict(frozen=True)

    id: str
    title: str
    # Merchandising fields: a commerce UI is unusable without an image, and an
    # agent recommending a product should be able to link the shopper to it.
    image_url: str | None = None
    image_alt: str | None = None
    online_store_url: str | None = None
    description: str | None = None
    vendor: str | None = None
    category: str | None = None
    tags: list[str] = []
    status: str = "active"
    variants: list[ShopifyVariantDTO] = []
    raw: dict = {}


class ShopifyDraftOrderDTO(BaseModel):
    model_config = ConfigDict(frozen=True)

    id: str
    status: str
    subtotal: Decimal
    tax: Decimal
    shipping: Decimal
    total: Decimal
    currency: str
    invoice_url: str | None = None
    line_items: list[dict] = []


class ShopifyOrderDTO(BaseModel):
    model_config = ConfigDict(frozen=True)

    id: str
    name: str
    financial_status: str
    fulfillment_status: str | None = None
    total: Decimal
    currency: str
    customer_id: str | None = None
    created_at: str | None = None
    tags: list[str] = []
    line_items: list[dict] = []


class ShopifyCustomerDTO(BaseModel):
    model_config = ConfigDict(frozen=True)

    id: str
    email: str | None = None
    display_name: str | None = None
    orders_count: int = 0
    total_spent: Decimal = Decimal("0")
    currency: str = "INR"
    tags: list[str] = []


class ShopifyDiscountDTO(BaseModel):
    """Normalized result of creating a Shopify discount code
    (`discountCodeBasicCreate`). `code` is what a shopper types at checkout;
    it is distinct from `id` (the discount node's gid)."""

    model_config = ConfigDict(frozen=True)

    id: str
    code: str
    title: str
    status: str


@runtime_checkable
class ShopifyPort(Protocol):
    """Implemented by shopify.client.ShopifyClient. Commerce/* and mcp/* code
    against this Protocol, never the concrete class, so they can be exercised
    with a fake in tests without network access."""

    async def search_products(
        self, *, query: str | None = None, category: str | None = None, limit: int = 20
    ) -> list[ShopifyProductDTO]: ...

    async def get_product(self, product_id: str) -> ShopifyProductDTO | None: ...

    async def get_inventory(self, variant_id: str) -> int | None: ...

    async def create_draft_order(
        self, *, lines: list[tuple[str, int]], currency: str
    ) -> ShopifyDraftOrderDTO: ...

    async def get_draft_order(self, draft_order_id: str) -> ShopifyDraftOrderDTO | None:
        """Re-fetch a draft order's current computed pricing. Shopify recomputes
        draft order line prices from live variant prices unless the draft order
        was explicitly completed/locked, so this is the mechanism that surfaces a
        price change between approval and payment (prompt.md s21/s30)."""
        ...

    async def complete_draft_order(self, draft_order_id: str) -> ShopifyOrderDTO: ...

    async def get_order(self, order_id: str) -> ShopifyOrderDTO | None: ...

    async def create_customer(self, *, email: str, display_name: str | None = None) -> str | None:
        """Mirror a shopper into Shopify as a Customer; returns the Shopify gid.

        Returns None when the integration is not in a position to create one
        (e.g. demo mode). Raises ShopifyProtectedDataError when Shopify refuses
        for lack of the `write_customers` scope or protected-customer-data
        approval -- callers treat that as non-fatal, since a local customer must
        remain usable either way.
        """
        ...

    def verify_webhook(self, body: bytes, hmac_header: str) -> bool: ...

    async def list_orders(
        self, *, since: str | None = None, limit: int = 100
    ) -> list[ShopifyOrderDTO]:
        """List orders (optionally since an ISO-8601 timestamp), newest first.
        Used only for growth analytics -- never for anything payment-authoritative;
        Payment.status is always derived from Razorpay, never from this."""
        ...

    async def list_customers(self, *, limit: int = 100) -> list[ShopifyCustomerDTO]:
        """List customers with their aggregate order stats, for segmenting
        e.g. "loyal customers" by orders_count/total_spent."""
        ...

    async def create_discount_code(
        self,
        *,
        title: str,
        code: str,
        percentage: Decimal,
        customer_ids: list[str] | None = None,
    ) -> ShopifyDiscountDTO:
        """Create a real, live basic discount code (`discountCodeBasicCreate`).
        `customer_ids` restricts eligibility to that customer segment when
        given; omitted means store-wide. This is the only ShopifyPort method a
        merchant-companion agent may call to mutate live store state, and it
        is only ever invoked after a human admin has approved the campaign
        that requested it -- see commerce/growth.py:launch_campaign."""
        ...

    async def seed_synthetic_orders(
        self, *, count: int, tag: str = "acs-synthetic"
    ) -> list[ShopifyOrderDTO]:
        """Create `count` clearly-tagged synthetic orders so analytics has
        something to compute against. Every created order/customer carries
        `tag` so an admin can find and remove them later; this must never be
        called without the admin explicitly requesting it (Scope.DATA_SEED_WRITE)."""
        ...

    async def seed_synthetic_customers(
        self, *, count: int, tag: str = "acs-synthetic"
    ) -> list[ShopifyCustomerDTO]:
        """Create `count` clearly-tagged synthetic customers. See
        seed_synthetic_orders for the tagging/consent invariant."""
        ...

    async def deactivate_discount_code(self, discount_id: str) -> ShopifyDiscountDTO:
        """Reverse a launched campaign (commerce/growth.py:reverse_campaign)
        by disabling its discount code -- `discount_id` is the discount
        node's gid (Campaign.shopify_discount_id), not the redeemable code
        string. The code and its usage history remain visible in Shopify;
        it simply can no longer be redeemed. Dashboard-only action -- there
        is deliberately no MCP tool that can call this."""
        ...

    async def delete_synthetic_data(self, *, tag: str = "acs-synthetic") -> dict:
        """Permanently removes every order/customer created by
        seed_synthetic_orders/seed_synthetic_customers under `tag`. Returns
        {"orders_deleted": int, "customers_deleted": int}. Dashboard-only,
        gated by the same Scope.DATA_SEED_WRITE that created the data."""
        ...


class RazorpayOrderDTO(BaseModel):
    model_config = ConfigDict(frozen=True)

    id: str
    amount_minor_units: int
    currency: str
    status: str
    receipt: str | None = None


class RazorpayPaymentDTO(BaseModel):
    model_config = ConfigDict(frozen=True)

    id: str
    order_id: str
    status: str
    amount_minor_units: int
    currency: str
    method: str | None = None
    error_code: str | None = None
    error_description: str | None = None


@runtime_checkable
class RazorpayPort(Protocol):
    """Implemented by razorpay.client.RazorpayClient."""

    async def create_order(
        self, *, amount_minor_units: int, currency: str, receipt: str, notes: dict[str, str]
    ) -> RazorpayOrderDTO: ...

    async def fetch_order(self, order_id: str) -> RazorpayOrderDTO: ...

    async def fetch_payment(self, payment_id: str) -> RazorpayPaymentDTO: ...

    async def fetch_payments_for_order(self, order_id: str) -> list[RazorpayPaymentDTO]:
        """Lists every payment attempt Razorpay has recorded against this
        order. Needed for pull-path reconciliation (prompt.md s28) when a
        Payment row's razorpay_payment_id is still unknown -- e.g. its webhook
        was never delivered -- so we have no id to call fetch_payment with.
        Razorpay's own order.payments() endpoint is the mechanism Razorpay
        itself provides for exactly this case."""
        ...

    def verify_payment_signature(self, *, order_id: str, payment_id: str, signature: str) -> bool: ...

    def verify_webhook_signature(self, *, body: bytes, signature: str) -> bool: ...
