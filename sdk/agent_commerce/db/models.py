"""SQLAlchemy 2.x ORM models -- the database ERD for the Agent Commerce control plane.

Ownership rules encoded here (see prompt.md ss18, 51):
  - Merchant/Product/Variant/Cart/Checkout/Order rows mirror Shopify-owned state;
    Shopify remains authoritative, this is a local projection for search/audit/policy.
  - Payment/RazorpayOrder rows mirror Razorpay-owned state; Razorpay remains authoritative.
  - User/Agent/AgentGrant/Policy/Approval/AuditEvent are owned by our SDK -- no
    external system has a competing source of truth for these.

Every resource that an agent can reach carries a `user_id` (directly or via its
parent Cart/Checkout) so ownership checks in identity/grants.py have a single
column to compare against RequestContext.user_id.
"""
from __future__ import annotations

import uuid
from datetime import datetime
from decimal import Decimal

from sqlalchemy import (
    BigInteger,
    Boolean,
    DateTime,
    ForeignKey,
    Index,
    Integer,
    Numeric,
    String,
    Text,
    UniqueConstraint,
)
from sqlalchemy import Enum as SAEnum
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.orm import Mapped, mapped_column, relationship

from agent_commerce.core.types import (
    AgentGrantStatus,
    AgentKind,
    ApprovalStatus,
    CampaignStatus,
    CampaignType,
    CheckoutStatus,
    MerchantStatus,
    OrderStatus,
    PaymentStatus,
    SupportTicketStatus,
    UserRole,
)
from agent_commerce.db.base import Base, utcnow


def _uuid() -> str:
    return str(uuid.uuid4())


def _str_enum(enum_cls, *, length: int):
    """SQLAlchemy column type for a str-subclassed Python Enum.

    Bug this fixes: every status/state column below was previously declared
    as a plain `String`, with the Python Enum only present in the `Mapped[...]`
    type hint. Writing an enum member worked transparently (our enums
    subclass str, so the member IS a string), but SQLAlchemy has no way to
    know a freshly-loaded row's string needs converting back -- a row loaded
    via a fresh query (not just-created in the same session) got a plain
    `str` in `.status`, and any `.status.value` access raised AttributeError.
    Confirmed by direct reproduction against a real Postgres round-trip.

    `native_enum=False` keeps the underlying column a VARCHAR (no Postgres
    native ENUM type, no migration needed -- the DDL is unchanged as long as
    `length` matches the column's prior String(length)). `create_constraint=
    False` likewise avoids adding a CHECK constraint that would show up as a
    schema diff. `values_callable` stores/reads `.value` (not `.name` --
    MerchantStatus/AgentGrantStatus have lowercase values with uppercase
    member names, e.g. `ACTIVE = "active"`) so this matches data already
    written by the buggy code path with no backfill required.
    """
    return SAEnum(
        enum_cls,
        native_enum=False,
        length=length,
        create_constraint=False,
        validate_strings=True,
        values_callable=lambda obj: [e.value for e in obj],
    )


class TimestampMixin:
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow, nullable=False)
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), default=utcnow, onupdate=utcnow, nullable=False
    )


# ---------------------------------------------------------------------------
# Merchant
# ---------------------------------------------------------------------------


class Merchant(TimestampMixin, Base):
    __tablename__ = "merchants"

    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=_uuid)
    owner_user_id: Mapped[str] = mapped_column(String(36), ForeignKey("users.id"), nullable=False)
    name: Mapped[str] = mapped_column(String(255), nullable=False)
    status: Mapped[MerchantStatus] = mapped_column(
        _str_enum(MerchantStatus, length=20), default=MerchantStatus.PENDING, nullable=False
    )

    # Shopify connection
    shopify_shop_domain: Mapped[str | None] = mapped_column(String(255), unique=True, nullable=True)
    shopify_access_token_encrypted: Mapped[str | None] = mapped_column(Text, nullable=True)
    shopify_scopes: Mapped[str | None] = mapped_column(Text, nullable=True)
    shopify_connected_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)

    # Razorpay connection (test-mode key id is not secret; secret is encrypted)
    razorpay_key_id: Mapped[str | None] = mapped_column(String(255), nullable=True)
    razorpay_key_secret_encrypted: Mapped[str | None] = mapped_column(Text, nullable=True)
    razorpay_connected_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)

    last_synced_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)

    products: Mapped[list[Product]] = relationship(back_populates="merchant")


# ---------------------------------------------------------------------------
# Identity: User / Agent / AgentGrant / Session
# ---------------------------------------------------------------------------


class User(TimestampMixin, Base):
    __tablename__ = "users"

    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=_uuid)
    email: Mapped[str] = mapped_column(String(255), unique=True, nullable=False)
    display_name: Mapped[str | None] = mapped_column(String(255), nullable=True)
    password_hash: Mapped[str | None] = mapped_column(String(255), nullable=True)
    # Defaults to CUSTOMER so the safer role is what you get by accident, and so
    # existing User(...) construction (tests/conftest.py) keeps working.
    role: Mapped[UserRole] = mapped_column(
        _str_enum(UserRole, length=20), default=UserRole.CUSTOMER, nullable=False
    )
    # Set when this shopper was mirrored into Shopify as a Customer record.
    # Nullable: Shopify may refuse (missing write_customers scope or protected
    # customer data approval), and a local customer must still work.
    shopify_customer_id: Mapped[str | None] = mapped_column(String(64), nullable=True)


class Agent(TimestampMixin, Base):
    """An AI agent identity a user has registered. Not the LLM itself -- a durable
    record the user controls (name it, revoke it, inspect its grants)."""

    __tablename__ = "agents"

    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=_uuid)
    user_id: Mapped[str] = mapped_column(String(36), ForeignKey("users.id"), nullable=False)
    name: Mapped[str] = mapped_column(String(255), nullable=False)
    description: Mapped[str | None] = mapped_column(Text, nullable=True)
    # Routing/UX label only -- the actual security boundary is always
    # AgentGrant.scopes, never this field (see core.types.AgentKind).
    kind: Mapped[AgentKind] = mapped_column(
        _str_enum(AgentKind, length=30), default=AgentKind.SHOPPER, nullable=False
    )


class AgentGrant(TimestampMixin, Base):
    """Delegated authorization: user -> agent -> merchant, with scopes and optional
    per-grant limit overrides. See prompt.md s18."""

    __tablename__ = "agent_grants"

    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=_uuid)
    user_id: Mapped[str] = mapped_column(String(36), ForeignKey("users.id"), nullable=False)
    agent_id: Mapped[str] = mapped_column(String(36), ForeignKey("agents.id"), nullable=False)
    merchant_id: Mapped[str] = mapped_column(String(36), ForeignKey("merchants.id"), nullable=False)

    scopes: Mapped[list[str]] = mapped_column(JSONB, nullable=False, default=list)
    status: Mapped[AgentGrantStatus] = mapped_column(
        _str_enum(AgentGrantStatus, length=20), default=AgentGrantStatus.ACTIVE, nullable=False
    )
    expires_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)

    # Optional overrides; NULL means "defer to the user's active Policy".
    max_transaction_amount: Mapped[Decimal | None] = mapped_column(Numeric(12, 2), nullable=True)
    daily_spend_limit: Mapped[Decimal | None] = mapped_column(Numeric(12, 2), nullable=True)
    approval_threshold: Mapped[Decimal | None] = mapped_column(Numeric(12, 2), nullable=True)
    allowed_categories: Mapped[list[str] | None] = mapped_column(JSONB, nullable=True)
    blocked_categories: Mapped[list[str] | None] = mapped_column(JSONB, nullable=True)

    __table_args__ = (Index("ix_agent_grants_lookup", "user_id", "agent_id", "merchant_id"),)


class AgentSession(TimestampMixin, Base):
    """An MCP session resolved from a bearer credential to a specific grant. Every
    MCP request must resolve to exactly one of these rows (prompt.md s16/s34)."""

    __tablename__ = "agent_sessions"

    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=_uuid)
    agent_grant_id: Mapped[str] = mapped_column(String(36), ForeignKey("agent_grants.id"), nullable=False)
    token_hash: Mapped[str] = mapped_column(String(255), unique=True, nullable=False)
    last_seen_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow, nullable=False)
    revoked_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)


# ---------------------------------------------------------------------------
# Policy (versioned, immutable once created)
# ---------------------------------------------------------------------------


class Policy(TimestampMixin, Base):
    """A user's versioned spending policy. Changing any field creates a new row
    with version = previous + 1; approvals retain the version active when created
    (prompt.md s41)."""

    __tablename__ = "policies"

    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=_uuid)
    user_id: Mapped[str] = mapped_column(String(36), ForeignKey("users.id"), nullable=False)
    version: Mapped[int] = mapped_column(Integer, nullable=False)
    is_active: Mapped[bool] = mapped_column(Boolean, default=True, nullable=False)

    max_transaction_amount: Mapped[Decimal] = mapped_column(Numeric(12, 2), nullable=False)
    daily_spend_limit: Mapped[Decimal] = mapped_column(Numeric(12, 2), nullable=False)
    approval_threshold: Mapped[Decimal] = mapped_column(Numeric(12, 2), nullable=False)
    allowed_categories: Mapped[list[str]] = mapped_column(JSONB, nullable=False, default=list)
    blocked_categories: Mapped[list[str]] = mapped_column(JSONB, nullable=False, default=list)
    require_approval_for_new_merchant: Mapped[bool] = mapped_column(Boolean, default=False, nullable=False)

    __table_args__ = (UniqueConstraint("user_id", "version", name="uq_policies_user_version"),)


# ---------------------------------------------------------------------------
# Commerce projection: Product / Variant
# ---------------------------------------------------------------------------


class Product(TimestampMixin, Base):
    __tablename__ = "products"

    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=_uuid)
    merchant_id: Mapped[str] = mapped_column(String(36), ForeignKey("merchants.id"), nullable=False)
    shopify_product_id: Mapped[str] = mapped_column(String(64), nullable=False)

    title: Mapped[str] = mapped_column(String(500), nullable=False)
    description: Mapped[str | None] = mapped_column(Text, nullable=True)
    vendor: Mapped[str | None] = mapped_column(String(255), nullable=True)
    category: Mapped[str | None] = mapped_column(String(255), nullable=True)
    tags: Mapped[list[str]] = mapped_column(JSONB, nullable=False, default=list)
    status: Mapped[str] = mapped_column(String(20), default="active", nullable=False)
    # Merchandising: Shopify CDN image + storefront link, so the chat UI can
    # render real product cards instead of a wall of text.
    image_url: Mapped[str | None] = mapped_column(Text, nullable=True)
    image_alt: Mapped[str | None] = mapped_column(Text, nullable=True)
    online_store_url: Mapped[str | None] = mapped_column(Text, nullable=True)
    raw_json: Mapped[dict] = mapped_column(JSONB, nullable=False, default=dict)
    synced_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow, nullable=False)

    merchant: Mapped[Merchant] = relationship(back_populates="products")
    # selectin: SQLAlchemy's async ORM raises MissingGreenlet on an unawaited
    # implicit lazy load, so any relationship code accesses as a plain
    # attribute (not through an explicit awaited query) must be eager-loaded.
    variants: Mapped[list[ProductVariant]] = relationship(
        back_populates="product", cascade="all, delete-orphan", lazy="selectin"
    )

    __table_args__ = (
        UniqueConstraint("merchant_id", "shopify_product_id", name="uq_products_merchant_shopify_id"),
        Index("ix_products_title", "title"),
        Index("ix_products_category", "category"),
    )


class ProductVariant(TimestampMixin, Base):
    __tablename__ = "product_variants"

    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=_uuid)
    product_id: Mapped[str] = mapped_column(String(36), ForeignKey("products.id"), nullable=False)
    shopify_variant_id: Mapped[str] = mapped_column(String(64), nullable=False)

    title: Mapped[str] = mapped_column(String(255), nullable=False)
    sku: Mapped[str | None] = mapped_column(String(255), nullable=True)
    price_amount: Mapped[Decimal] = mapped_column(Numeric(12, 2), nullable=False)
    currency: Mapped[str] = mapped_column(String(3), nullable=False, default="INR")
    inventory_quantity: Mapped[int] = mapped_column(Integer, default=0, nullable=False)
    # Defaults True (the stricter reading): an untracked variant reports
    # quantity 0 from Shopify while still being sellable, so policy must know
    # the difference between "0 in stock" and "stock not counted".
    inventory_tracked: Mapped[bool] = mapped_column(Boolean, default=True, nullable=False)
    available: Mapped[bool] = mapped_column(Boolean, default=True, nullable=False)
    raw_json: Mapped[dict] = mapped_column(JSONB, nullable=False, default=dict)

    product: Mapped[Product] = relationship(back_populates="variants")

    __table_args__ = (
        UniqueConstraint("product_id", "shopify_variant_id", name="uq_variants_product_shopify_id"),
    )


# ---------------------------------------------------------------------------
# Cart / Checkout
# ---------------------------------------------------------------------------


class Cart(TimestampMixin, Base):
    __tablename__ = "carts"

    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=_uuid)
    merchant_id: Mapped[str] = mapped_column(String(36), ForeignKey("merchants.id"), nullable=False)
    user_id: Mapped[str] = mapped_column(String(36), ForeignKey("users.id"), nullable=False)
    agent_id: Mapped[str] = mapped_column(String(36), ForeignKey("agents.id"), nullable=False)
    status: Mapped[str] = mapped_column(String(20), default="active", nullable=False)

    # selectin: see Product.variants above -- every call site in commerce/cart.py
    # and commerce/checkout.py accesses cart.items as a plain attribute.
    items: Mapped[list[CartItem]] = relationship(
        back_populates="cart", cascade="all, delete-orphan", lazy="selectin"
    )

    __table_args__ = (Index("ix_carts_user", "user_id"),)


class CartItem(TimestampMixin, Base):
    __tablename__ = "cart_items"

    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=_uuid)
    cart_id: Mapped[str] = mapped_column(String(36), ForeignKey("carts.id"), nullable=False)
    variant_id: Mapped[str] = mapped_column(String(36), ForeignKey("product_variants.id"), nullable=False)
    quantity: Mapped[int] = mapped_column(Integer, nullable=False)

    cart: Mapped[Cart] = relationship(back_populates="items")
    variant: Mapped[ProductVariant] = relationship()


class Checkout(TimestampMixin, Base):
    """A checkout pins the exact commerce state (products/quantities/total) that
    policy evaluation and approval are bound to. Backed by a Shopify Draft Order
    once created there. See prompt.md s21 (fingerprint) and s25 (no divergent
    local checkout model -- this row is a control-plane pointer + snapshot, not a
    replacement source of truth)."""

    __tablename__ = "checkouts"

    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=_uuid)
    merchant_id: Mapped[str] = mapped_column(String(36), ForeignKey("merchants.id"), nullable=False)
    user_id: Mapped[str] = mapped_column(String(36), ForeignKey("users.id"), nullable=False)
    agent_id: Mapped[str] = mapped_column(String(36), ForeignKey("agents.id"), nullable=False)
    cart_id: Mapped[str] = mapped_column(String(36), ForeignKey("carts.id"), nullable=False)

    shopify_draft_order_id: Mapped[str | None] = mapped_column(String(255), nullable=True)
    status: Mapped[CheckoutStatus] = mapped_column(
        _str_enum(CheckoutStatus, length=30), default=CheckoutStatus.CREATED, nullable=False
    )

    currency: Mapped[str] = mapped_column(String(3), nullable=False, default="INR")
    subtotal_amount: Mapped[Decimal] = mapped_column(Numeric(12, 2), nullable=False)
    tax_amount: Mapped[Decimal] = mapped_column(Numeric(12, 2), nullable=False, default=Decimal("0"))
    shipping_amount: Mapped[Decimal] = mapped_column(Numeric(12, 2), nullable=False, default=Decimal("0"))
    total_amount: Mapped[Decimal] = mapped_column(Numeric(12, 2), nullable=False)

    line_items_snapshot: Mapped[list[dict]] = mapped_column(JSONB, nullable=False, default=list)
    fingerprint: Mapped[str] = mapped_column(String(64), nullable=False)
    category: Mapped[str | None] = mapped_column(String(255), nullable=True)

    expires_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)

    __table_args__ = (Index("ix_checkouts_user", "user_id"), Index("ix_checkouts_fingerprint", "fingerprint"))


# ---------------------------------------------------------------------------
# Approval
# ---------------------------------------------------------------------------


class Approval(TimestampMixin, Base):
    """Bound to the exact checkout fingerprint + policy version active at request
    time (prompt.md s21/s42). If the checkout's live fingerprint diverges from
    `checkout_fingerprint` before payment, the approval is INVALIDATED."""

    __tablename__ = "approvals"

    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=_uuid)
    checkout_id: Mapped[str] = mapped_column(String(36), ForeignKey("checkouts.id"), nullable=False)
    user_id: Mapped[str] = mapped_column(String(36), ForeignKey("users.id"), nullable=False)
    agent_id: Mapped[str] = mapped_column(String(36), ForeignKey("agents.id"), nullable=False)
    merchant_id: Mapped[str] = mapped_column(String(36), ForeignKey("merchants.id"), nullable=False)

    status: Mapped[ApprovalStatus] = mapped_column(
        _str_enum(ApprovalStatus, length=20), default=ApprovalStatus.PENDING, nullable=False
    )
    checkout_fingerprint: Mapped[str] = mapped_column(String(64), nullable=False)
    policy_version: Mapped[int] = mapped_column(Integer, nullable=False)
    amount: Mapped[Decimal] = mapped_column(Numeric(12, 2), nullable=False)
    currency: Mapped[str] = mapped_column(String(3), nullable=False)
    reason_codes: Mapped[list[str]] = mapped_column(JSONB, nullable=False, default=list)
    evidence: Mapped[list[dict]] = mapped_column(JSONB, nullable=False, default=list)

    decided_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    expires_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)

    __table_args__ = (Index("ix_approvals_checkout", "checkout_id"),)


# ---------------------------------------------------------------------------
# Order (local pointer to the Shopify order; Shopify remains authoritative)
# ---------------------------------------------------------------------------


class Order(TimestampMixin, Base):
    __tablename__ = "orders"

    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=_uuid)
    merchant_id: Mapped[str] = mapped_column(String(36), ForeignKey("merchants.id"), nullable=False)
    user_id: Mapped[str] = mapped_column(String(36), ForeignKey("users.id"), nullable=False)
    checkout_id: Mapped[str] = mapped_column(String(36), ForeignKey("checkouts.id"), nullable=False)

    shopify_order_id: Mapped[str | None] = mapped_column(String(255), nullable=True)
    status: Mapped[OrderStatus] = mapped_column(
        _str_enum(OrderStatus, length=30), default=OrderStatus.CREATED, nullable=False
    )
    total_amount: Mapped[Decimal] = mapped_column(Numeric(12, 2), nullable=False)
    currency: Mapped[str] = mapped_column(String(3), nullable=False)

    __table_args__ = (Index("ix_orders_user", "user_id"),)


# ---------------------------------------------------------------------------
# Razorpay: order + payment projections
# ---------------------------------------------------------------------------


class RazorpayOrderRecord(TimestampMixin, Base):
    __tablename__ = "razorpay_orders"

    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=_uuid)
    checkout_id: Mapped[str] = mapped_column(String(36), ForeignKey("checkouts.id"), nullable=False)
    razorpay_order_id: Mapped[str] = mapped_column(String(255), unique=True, nullable=False)
    amount_minor_units: Mapped[int] = mapped_column(BigInteger, nullable=False)
    currency: Mapped[str] = mapped_column(String(3), nullable=False)
    status: Mapped[str] = mapped_column(String(30), nullable=False, default="created")
    raw_json: Mapped[dict] = mapped_column(JSONB, nullable=False, default=dict)


class Payment(TimestampMixin, Base):
    """Local projection of Razorpay payment state. Razorpay remains authoritative;
    status here is only ever set from a verified Razorpay API response or a
    signature-verified webhook (prompt.md s27)."""

    __tablename__ = "payments"

    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=_uuid)
    checkout_id: Mapped[str] = mapped_column(String(36), ForeignKey("checkouts.id"), nullable=False)
    razorpay_order_id: Mapped[str] = mapped_column(String(255), nullable=False)
    razorpay_payment_id: Mapped[str | None] = mapped_column(String(255), nullable=True)

    status: Mapped[PaymentStatus] = mapped_column(
        _str_enum(PaymentStatus, length=20), default=PaymentStatus.CREATED, nullable=False
    )
    amount_minor_units: Mapped[int] = mapped_column(BigInteger, nullable=False)
    currency: Mapped[str] = mapped_column(String(3), nullable=False)
    failure_reason: Mapped[str | None] = mapped_column(Text, nullable=True)
    raw_webhook_payload: Mapped[dict | None] = mapped_column(JSONB, nullable=True)

    __table_args__ = (
        Index("ix_payments_checkout", "checkout_id"),
        Index("ix_payments_razorpay_payment_id", "razorpay_payment_id"),
    )


# ---------------------------------------------------------------------------
# Webhook dedup + idempotency
# ---------------------------------------------------------------------------


class WebhookEvent(Base):
    """Dedup ledger for inbound webhooks. Unique (source, event_id) guarantees a
    duplicate delivery is a no-op (prompt.md s10/s28)."""

    __tablename__ = "webhook_events"

    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=_uuid)
    source: Mapped[str] = mapped_column(String(20), nullable=False)  # "shopify" | "razorpay"
    event_id: Mapped[str] = mapped_column(String(255), nullable=False)
    event_type: Mapped[str] = mapped_column(String(100), nullable=False)
    payload_hash: Mapped[str] = mapped_column(String(64), nullable=False)
    received_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow, nullable=False)
    processed_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)

    __table_args__ = (UniqueConstraint("source", "event_id", name="uq_webhook_events_source_event_id"),)


class IdempotencyRecord(Base):
    """Generic idempotency ledger for mutating SDK operations (checkout payment
    execution, approval execution) keyed by a caller-supplied idempotency key."""

    __tablename__ = "idempotency_records"

    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=_uuid)
    idempotency_key: Mapped[str] = mapped_column(String(255), nullable=False)
    scope: Mapped[str] = mapped_column(String(100), nullable=False)
    request_hash: Mapped[str] = mapped_column(String(64), nullable=False)
    response_snapshot: Mapped[dict | None] = mapped_column(JSONB, nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow, nullable=False)

    __table_args__ = (
        UniqueConstraint("scope", "idempotency_key", name="uq_idempotency_scope_key"),
    )


# ---------------------------------------------------------------------------
# Chat conversation persistence
# ---------------------------------------------------------------------------


class Conversation(TimestampMixin, Base):
    """Persisted chat history for one agent + one chatting user. A single
    JSONB blob of the OpenAI/Ollama-format message list
    (agent/types.py:ConversationState.messages) -- same pattern as
    Checkout.line_items_snapshot/Campaign.target_segment, deliberately not a
    normalized per-message child table, since nothing here ever needs to
    query into individual messages. api/app/routes/chat.py is the only
    writer; it loads the row, mutates .messages, and lets the ORM's
    onupdate=utcnow timestamp track "most recently active" for the
    resume-list ordering."""

    __tablename__ = "conversations"

    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=_uuid)
    agent_id: Mapped[str] = mapped_column(String(36), ForeignKey("agents.id"), nullable=False)
    user_id: Mapped[str] = mapped_column(String(36), ForeignKey("users.id"), nullable=False)
    messages: Mapped[list[dict]] = mapped_column(JSONB, nullable=False, default=list)

    __table_args__ = (Index("ix_conversations_agent_user", "agent_id", "user_id"),)


# ---------------------------------------------------------------------------
# Growth: Campaign / MetricsSnapshot
# ---------------------------------------------------------------------------


class Campaign(TimestampMixin, Base):
    """A growth action proposed by a merchant-companion agent. Never touches
    Shopify at creation time -- status must reach ADMIN_APPROVED (a human
    decision, mirroring Approval.decide for payments) before
    commerce/growth.py:launch_campaign is allowed to create the real
    discount code. See core.types.CAMPAIGN_TRANSITIONS for the legal state
    machine."""

    __tablename__ = "campaigns"

    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=_uuid)
    merchant_id: Mapped[str] = mapped_column(String(36), ForeignKey("merchants.id"), nullable=False)
    created_by_agent_id: Mapped[str | None] = mapped_column(
        String(36), ForeignKey("agents.id"), nullable=True
    )
    approved_by_user_id: Mapped[str | None] = mapped_column(
        String(36), ForeignKey("users.id"), nullable=True
    )

    type: Mapped[CampaignType] = mapped_column(_str_enum(CampaignType, length=30), nullable=False)
    status: Mapped[CampaignStatus] = mapped_column(
        _str_enum(CampaignStatus, length=20), default=CampaignStatus.DRAFT, nullable=False
    )

    title: Mapped[str] = mapped_column(String(255), nullable=False)
    # The agent's evidence-backed explanation for why this campaign was
    # proposed -- rendered verbatim to the admin, same "never invent a fact
    # not already in evidence" discipline as policy/evaluator.py:explain.
    rationale: Mapped[str] = mapped_column(Text, nullable=False)
    target_segment: Mapped[dict] = mapped_column(JSONB, nullable=False, default=dict)
    discount_percent: Mapped[Decimal | None] = mapped_column(Numeric(5, 2), nullable=True)

    shopify_discount_code: Mapped[str | None] = mapped_column(String(255), nullable=True)
    # The discount node's gid, distinct from the redeemable code string above --
    # needed to call ShopifyPort.deactivate_discount_code (Shopify's
    # discountCodeDeactivate takes the node id, not the code) on reversal.
    shopify_discount_id: Mapped[str | None] = mapped_column(String(255), nullable=True)
    decided_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    launched_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    reversed_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    failure_reason: Mapped[str | None] = mapped_column(Text, nullable=True)

    __table_args__ = (Index("ix_campaigns_merchant", "merchant_id"),)


class MetricsSnapshot(Base):
    """Append-only revenue/order metrics for one merchant over one period.
    `source` distinguishes a pre-campaign baseline from a post-campaign
    reading so the dashboard's "growth from the agent" view only ever
    compares like-for-like windows, never an unfounded causal claim."""

    __tablename__ = "metrics_snapshots"

    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=_uuid)
    merchant_id: Mapped[str] = mapped_column(String(36), ForeignKey("merchants.id"), nullable=False)
    campaign_id: Mapped[str | None] = mapped_column(String(36), ForeignKey("campaigns.id"), nullable=True)

    period_start: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    period_end: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    revenue: Mapped[Decimal] = mapped_column(Numeric(12, 2), nullable=False)
    order_count: Mapped[int] = mapped_column(Integer, nullable=False)
    aov: Mapped[Decimal] = mapped_column(Numeric(12, 2), nullable=False)
    source: Mapped[str] = mapped_column(String(20), nullable=False)  # "baseline" | "post_campaign"
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow, nullable=False)

    __table_args__ = (Index("ix_metrics_snapshots_merchant", "merchant_id"),)


# ---------------------------------------------------------------------------
# Customer support: SupportTicket
# ---------------------------------------------------------------------------


class SupportTicket(TimestampMixin, Base):
    """A customer-support case raised by the support agent (or a dashboard
    user) against one merchant.

    Created when support/service.py's deterministic policy ESCALATES a
    message (or a user explicitly opens one); resolved only by a human admin
    via REST/dashboard -- an agent grant can create/read its own tickets but
    never move one to RESOLVED, mirroring the approval/campaign rule that the
    actor proposing an action never approves its completion. `source_action`
    records whether the ticket came from the workflow's AUTO_HANDLE path
    (explicit ask) or ESCALATE path, and `details` (JSONB) keeps the intent,
    confidence, policy reason and retrieved-evidence ids that produced it --
    the same evidence-backed discipline as audit DecisionRecords."""

    __tablename__ = "support_tickets"

    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=_uuid)
    merchant_id: Mapped[str] = mapped_column(String(36), ForeignKey("merchants.id"), nullable=False)
    user_id: Mapped[str] = mapped_column(String(36), ForeignKey("users.id"), nullable=False)
    agent_id: Mapped[str | None] = mapped_column(String(36), ForeignKey("agents.id"), nullable=True)
    order_id: Mapped[str | None] = mapped_column(String(36), ForeignKey("orders.id"), nullable=True)

    subject: Mapped[str | None] = mapped_column(String(255), nullable=True)
    message: Mapped[str] = mapped_column(Text, nullable=False)
    intent: Mapped[str] = mapped_column(String(50), nullable=False, default="unknown")
    source_action: Mapped[str] = mapped_column(String(20), nullable=False, default="ESCALATE")
    priority: Mapped[str] = mapped_column(String(10), nullable=False, default="normal")
    status: Mapped[SupportTicketStatus] = mapped_column(
        _str_enum(SupportTicketStatus, length=20), default=SupportTicketStatus.OPEN, nullable=False
    )

    policy_reason: Mapped[str | None] = mapped_column(Text, nullable=True)
    intent_confidence: Mapped[Decimal | None] = mapped_column(Numeric(5, 4), nullable=True)
    resolution_note: Mapped[str | None] = mapped_column(Text, nullable=True)
    resolved_by_user_id: Mapped[str | None] = mapped_column(String(36), ForeignKey("users.id"), nullable=True)
    resolved_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    details: Mapped[dict] = mapped_column(JSONB, nullable=False, default=dict)

    __table_args__ = (
        Index("ix_support_tickets_merchant_status", "merchant_id", "status"),
        Index("ix_support_tickets_user", "user_id"),
    )


# ---------------------------------------------------------------------------
# Audit ledger
# ---------------------------------------------------------------------------


class AuditEvent(Base):
    """Append-only audit ledger. Field set matches prompt.md s31 exactly."""

    __tablename__ = "audit_events"

    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=_uuid)
    timestamp: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow, nullable=False)
    request_id: Mapped[str] = mapped_column(String(64), nullable=False)
    session_id: Mapped[str | None] = mapped_column(String(64), nullable=True)
    user_id: Mapped[str | None] = mapped_column(String(36), nullable=True)
    agent_id: Mapped[str | None] = mapped_column(String(36), nullable=True)
    merchant_id: Mapped[str | None] = mapped_column(String(36), nullable=True)
    source: Mapped[str] = mapped_column(String(50), nullable=False)  # e.g. "mcp", "api", "webhook"
    action: Mapped[str] = mapped_column(String(100), nullable=False)
    resource_type: Mapped[str | None] = mapped_column(String(50), nullable=True)
    resource_id: Mapped[str | None] = mapped_column(String(255), nullable=True)
    input_hash: Mapped[str | None] = mapped_column(String(64), nullable=True)
    policy_version: Mapped[int | None] = mapped_column(Integer, nullable=True)
    policy_decision: Mapped[str | None] = mapped_column(String(20), nullable=True)
    approval_id: Mapped[str | None] = mapped_column(String(36), nullable=True)
    shopify_resource_id: Mapped[str | None] = mapped_column(String(255), nullable=True)
    razorpay_order_id: Mapped[str | None] = mapped_column(String(255), nullable=True)
    razorpay_payment_id: Mapped[str | None] = mapped_column(String(255), nullable=True)
    result: Mapped[str] = mapped_column(String(20), nullable=False)  # "success" | "failure" | "denied"
    failure_reason: Mapped[str | None] = mapped_column(Text, nullable=True)
    metadata_json: Mapped[dict] = mapped_column(JSONB, nullable=False, default=dict)

    __table_args__ = (
        Index("ix_audit_events_user", "user_id"),
        Index("ix_audit_events_merchant", "merchant_id"),
        Index("ix_audit_events_action", "action"),
        Index("ix_audit_events_timestamp", "timestamp"),
    )
