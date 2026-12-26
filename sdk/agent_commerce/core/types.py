"""Shared enums and value objects used across the SDK.

These types are the contract every other module (shopify, razorpay, policy,
commerce, mcp, agent) imports. Do not duplicate these definitions elsewhere.
"""
from __future__ import annotations

from dataclasses import dataclass
from decimal import Decimal
from enum import Enum

# Matches the Numeric(12, 2) precision used for every money column in
# db/models.py. Postgres always returns a NUMERIC(12,2) value already
# quantized to 2 places (e.g. Decimal('1799.00')), but a Decimal constructed
# fresh in Python during the same request (e.g. from a literal, or an
# un-refreshed ORM attribute right after assignment) is NOT quantized until
# it round-trips through the database. Decimal('1799') == Decimal('1799.00')
# numerically, but str() of the two differs ("1799" vs "1799.00") -- so any
# code that formats a money value for output, hashing, or comparison must
# quantize first via money_str() below, or risk producing an inconsistent
# rendering of the exact same amount depending on incidental ORM refresh
# timing. commerce/fingerprint.py's fingerprint hash depends on this too.
MONEY_QUANTUM = Decimal("0.01")


def money_str(value: Decimal | str) -> str:
    """Canonical display/hash string for a monetary Decimal: always 2 places."""
    return str(Decimal(value).quantize(MONEY_QUANTUM))


class Currency(str, Enum):
    INR = "INR"
    USD = "USD"


@dataclass(frozen=True, slots=True)
class Money:
    """Exact monetary amount. Always Decimal, never float."""

    amount: Decimal
    currency: Currency

    def __post_init__(self) -> None:
        if not isinstance(self.amount, Decimal):
            raise TypeError("Money.amount must be a Decimal, never a float")

    def to_minor_units(self) -> int:
        """Convert to the smallest currency unit (e.g. paise for INR) for Razorpay."""
        return int((self.amount * Decimal(100)).to_integral_value())

    def __add__(self, other: Money) -> Money:
        if self.currency != other.currency:
            raise ValueError(f"currency mismatch: {self.currency} vs {other.currency}")
        return Money(self.amount + other.amount, self.currency)

    def __str__(self) -> str:
        return f"{self.amount} {self.currency.value}"


class Scope(str, Enum):
    """Delegated-authorization scopes grantable to an agent."""

    CATALOG_READ = "catalog:read"
    INVENTORY_READ = "inventory:read"
    CART_WRITE = "cart:write"
    CART_READ = "cart:read"
    ORDERS_READ = "orders:read"
    CHECKOUT_CREATE = "checkout:create"
    PAYMENT_REQUEST = "payment:request"
    PROFILE_READ = "profile:read"
    ANALYTICS_READ = "analytics:read"
    CAMPAIGN_WRITE = "campaign:write"
    DATA_SEED_WRITE = "data:seed_write"
    # Read your own pending approvals. Safe to grant broadly -- it only ever
    # lists approvals belonging to the grant's own user_id.
    APPROVAL_READ = "approval:read"
    # Approve/reject your own pending purchase from an external MCP client
    # (Claude, ChatGPT) instead of the dashboard.
    #
    # Deliberately NOT in any default scope set, and never issued to a shopper
    # agent by the assign-customer flow. Granting it to the same agent that
    # proposes purchases lets that agent approve its own request, which turns
    # the approval threshold from a two-party gate into a speed bump. Issue it
    # only for a grant a human is driving personally (their own Claude/ChatGPT
    # client). Ownership and the stale-fingerprint check still apply either
    # way, and commerce/checkout.py:decide_approval records source="mcp" so a
    # self-approval stays distinguishable from a human dashboard decision in
    # the audit ledger.
    APPROVAL_DECIDE = "approval:decide"
    # Customer-support agent (support/ package): ask grounded support questions
    # and read tickets, vs. explicitly raise a ticket. Deliberately disjoint
    # from the shopper scopes above -- a money-moving shopper grant can never
    # reach support tools, and a support grant can never move money. A support
    # agent may auto-create a ticket ONLY when it also holds SUPPORT_WRITE (see
    # support/service.py:handle_support_message); support:read alone returns
    # the escalated ticket draft without persisting anything.
    SUPPORT_READ = "support:read"
    SUPPORT_WRITE = "support:write"


class RiskLevel(str, Enum):
    READ = "READ"
    LOW_WRITE = "LOW_WRITE"
    HIGH_WRITE = "HIGH_WRITE"
    MONEY = "MONEY"


class PolicyDecision(str, Enum):
    ALLOW = "ALLOW"
    REQUIRES_APPROVAL = "REQUIRES_APPROVAL"
    DENY = "DENY"


class ApprovalStatus(str, Enum):
    PENDING = "PENDING"
    APPROVED = "APPROVED"
    REJECTED = "REJECTED"
    INVALIDATED = "INVALIDATED"


class CheckoutStatus(str, Enum):
    CREATED = "CREATED"
    AWAITING_APPROVAL = "AWAITING_APPROVAL"
    APPROVED = "APPROVED"
    PAYMENT_PENDING = "PAYMENT_PENDING"
    PAYMENT_FAILED = "PAYMENT_FAILED"
    PAID = "PAID"
    EXPIRED = "EXPIRED"
    CANCELLED = "CANCELLED"


# Legal checkout state transitions. Enforced by commerce/checkout.py.
CHECKOUT_TRANSITIONS: dict[CheckoutStatus, set[CheckoutStatus]] = {
    CheckoutStatus.CREATED: {CheckoutStatus.AWAITING_APPROVAL, CheckoutStatus.APPROVED, CheckoutStatus.EXPIRED, CheckoutStatus.CANCELLED},
    CheckoutStatus.AWAITING_APPROVAL: {CheckoutStatus.APPROVED, CheckoutStatus.EXPIRED, CheckoutStatus.CANCELLED, CheckoutStatus.AWAITING_APPROVAL},
    CheckoutStatus.APPROVED: {CheckoutStatus.PAYMENT_PENDING, CheckoutStatus.EXPIRED, CheckoutStatus.CANCELLED, CheckoutStatus.AWAITING_APPROVAL},
    CheckoutStatus.PAYMENT_PENDING: {CheckoutStatus.PAID, CheckoutStatus.PAYMENT_FAILED, CheckoutStatus.CANCELLED},
    CheckoutStatus.PAYMENT_FAILED: {CheckoutStatus.AWAITING_APPROVAL, CheckoutStatus.PAYMENT_PENDING, CheckoutStatus.CANCELLED},
    CheckoutStatus.PAID: set(),
    CheckoutStatus.EXPIRED: set(),
    CheckoutStatus.CANCELLED: set(),
}


class PaymentStatus(str, Enum):
    CREATED = "CREATED"
    PENDING = "PENDING"
    CAPTURED = "CAPTURED"
    FAILED = "FAILED"
    CANCELLED = "CANCELLED"
    UNKNOWN = "UNKNOWN"


PAYMENT_TRANSITIONS: dict[PaymentStatus, set[PaymentStatus]] = {
    PaymentStatus.CREATED: {PaymentStatus.PENDING, PaymentStatus.FAILED, PaymentStatus.CANCELLED, PaymentStatus.UNKNOWN},
    PaymentStatus.PENDING: {PaymentStatus.CAPTURED, PaymentStatus.FAILED, PaymentStatus.CANCELLED, PaymentStatus.UNKNOWN},
    PaymentStatus.CAPTURED: set(),
    PaymentStatus.FAILED: {PaymentStatus.PENDING},  # retry
    PaymentStatus.CANCELLED: set(),
    PaymentStatus.UNKNOWN: {PaymentStatus.PENDING, PaymentStatus.CAPTURED, PaymentStatus.FAILED, PaymentStatus.CANCELLED},
}


class OrderStatus(str, Enum):
    CREATED = "CREATED"
    PAYMENT_PENDING = "PAYMENT_PENDING"
    PAID = "PAID"
    PAYMENT_FAILED = "PAYMENT_FAILED"
    CANCELLED = "CANCELLED"


ORDER_TRANSITIONS: dict[OrderStatus, set[OrderStatus]] = {
    OrderStatus.CREATED: {OrderStatus.PAYMENT_PENDING, OrderStatus.CANCELLED},
    OrderStatus.PAYMENT_PENDING: {OrderStatus.PAID, OrderStatus.PAYMENT_FAILED, OrderStatus.CANCELLED},
    OrderStatus.PAYMENT_FAILED: {OrderStatus.PAYMENT_PENDING, OrderStatus.CANCELLED},
    OrderStatus.PAID: set(),
    OrderStatus.CANCELLED: set(),
}


class AgentGrantStatus(str, Enum):
    ACTIVE = "active"
    REVOKED = "revoked"
    EXPIRED = "expired"


class AgentKind(str, Enum):
    """What an Agent is for. Purely a routing/UX label -- the actual
    security boundary is always AgentGrant.scopes, never this field."""

    SHOPPER = "shopper"
    MERCHANT_COMPANION = "merchant_companion"
    # Customer-support persona (support/ package): answers shoppers' support
    # questions from grounded merchant knowledge and escalates the rest to a
    # human ticket queue. Routing/UX label only, exactly like the other kinds
    # -- the boundary is always the grant's support:* scopes.
    SUPPORT = "support"


class CampaignType(str, Enum):
    LOYALTY_DISCOUNT = "loyalty_discount"
    WINBACK = "winback"


class CampaignStatus(str, Enum):
    DRAFT = "draft"
    ADMIN_APPROVED = "admin_approved"
    REJECTED = "rejected"
    ACTIVE = "active"
    FAILED = "failed"
    REVERSED = "reversed"


# Legal campaign state transitions. Enforced by commerce/growth.py.
# DRAFT/REJECTED/FAILED are also the only statuses a campaign may be
# hard-deleted from (commerce/growth.py:delete_campaign) -- ACTIVE must be
# reversed first so a live Shopify discount code is never orphaned by
# deleting its local record out from under it.
CAMPAIGN_TRANSITIONS: dict[CampaignStatus, set[CampaignStatus]] = {
    CampaignStatus.DRAFT: {CampaignStatus.ADMIN_APPROVED, CampaignStatus.REJECTED},
    CampaignStatus.ADMIN_APPROVED: {CampaignStatus.ACTIVE, CampaignStatus.FAILED},
    CampaignStatus.REJECTED: set(),
    CampaignStatus.ACTIVE: {CampaignStatus.REVERSED},
    CampaignStatus.FAILED: set(),
    CampaignStatus.REVERSED: set(),
}

# Campaign rows may be hard-deleted only from these terminal-but-inert
# statuses -- never ACTIVE (would orphan a live Shopify discount code).
CAMPAIGN_DELETABLE_STATUSES: frozenset[CampaignStatus] = frozenset(
    {CampaignStatus.DRAFT, CampaignStatus.REJECTED, CampaignStatus.FAILED}
)


class SupportTicketStatus(str, Enum):
    """Lifecycle of a customer-support ticket (support/service.py).

    OPEN is where every escalated/created ticket starts; only a human admin
    (dashboard/REST) may move a ticket -- an agent can raise tickets and read
    its own, never resolve them, mirroring how decide_approval stays separate
    from the agent that proposed the purchase."""

    OPEN = "open"
    IN_PROGRESS = "in_progress"
    RESOLVED = "resolved"
    CLOSED = "closed"


# Legal support-ticket transitions. Enforced by support/service.py.
SUPPORT_TICKET_TRANSITIONS: dict[SupportTicketStatus, set[SupportTicketStatus]] = {
    SupportTicketStatus.OPEN: {SupportTicketStatus.IN_PROGRESS, SupportTicketStatus.RESOLVED, SupportTicketStatus.CLOSED},
    SupportTicketStatus.IN_PROGRESS: {SupportTicketStatus.RESOLVED, SupportTicketStatus.CLOSED},
    SupportTicketStatus.RESOLVED: {SupportTicketStatus.CLOSED},
    SupportTicketStatus.CLOSED: set(),
}


class UserRole(str, Enum):
    """Who a dashboard account is.

    ADMIN operates the store: connects Shopify/Razorpay, registers agents,
    issues grants, edits policy. CUSTOMER is a shopper: they can only chat with
    an agent an admin assigned to them, and approve their own purchases.

    The role lives on the account and is never accepted from a request body or
    a login form -- a self-selected role would be a bypassable security
    boundary (prompt.md s16/s17).
    """

    ADMIN = "admin"
    CUSTOMER = "customer"


class MerchantStatus(str, Enum):
    PENDING = "pending"
    ACTIVE = "active"
    DISABLED = "disabled"


@dataclass(frozen=True, slots=True)
class RequestContext:
    """Resolved identity attached to every SDK/MCP call. Never constructed from
    unauthenticated input -- always produced by identity/grants.py from a verified
    session or API credential."""

    user_id: str
    agent_id: str
    merchant_id: str
    agent_grant_id: str
    scopes: frozenset[Scope]
    session_id: str
    request_id: str
