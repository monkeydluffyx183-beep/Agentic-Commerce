"""Tool-input allowlisting (prompt.md s33/s14).

Every MCP/agent tool call's raw arguments (which ultimately originate from LLM
output, i.e. untrusted) must be validated against exactly one of these models
before touching any commerce/* function. Models use `extra="forbid"` so an
agent cannot smuggle additional fields (e.g. a raw GraphQL query string, a SQL
fragment, an arbitrary URL) through a tool call that only expects
`product_id`/`quantity`/etc. There is no passthrough tool and no "raw request"
field anywhere in this file -- that absence is the enforcement mechanism.
"""
from __future__ import annotations

from decimal import Decimal
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field, model_validator

from agent_commerce.core.errors import ToolNotAllowedError, ValidationError


class StrictModel(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)

    @model_validator(mode="before")
    @classmethod
    def _drop_explicit_nulls(cls, data):
        """Treat an explicit `null` as "not provided" so the field's default
        applies.

        Bug this fixes: LLM tool-callers routinely fill every declared
        parameter, sending `{"limit": null, "status": null}` rather than
        omitting them. Pydantic distinguishes those cases -- an explicit None
        for a non-optional field with a default (`limit: int = 50`) is a type
        error, not a fallback to the default -- so a well-formed call was
        rejected with "Input should be a valid integer". Observed against
        list_approvals; search_catalog and get_order_history had the same
        latent flaw.

        This does not weaken the allowlist: extra keys carrying real values
        are still rejected by extra="forbid", and a field where None is
        genuinely meaningful (`status: Literal[...] | None = None`) resolves
        to the same None either way.
        """
        if isinstance(data, dict):
            return {k: v for k, v in data.items() if v is not None}
        return data


class SearchCatalogInput(StrictModel):
    query: str | None = Field(default=None, max_length=200)
    category: str | None = Field(default=None, max_length=100)
    max_price: Decimal | None = None
    limit: int = Field(default=20, ge=1, le=50)


class GetProductInput(StrictModel):
    product_id: str = Field(max_length=128)


class GetInventoryInput(StrictModel):
    variant_id: str = Field(max_length=128)


class CartLineInput(StrictModel):
    variant_id: str = Field(max_length=128)
    quantity: int = Field(ge=1, le=100)


class CreateCartInput(StrictModel):
    lines: list[CartLineInput] = Field(min_length=1, max_length=20)


class GetCartInput(StrictModel):
    cart_id: str = Field(max_length=64)


class GetActiveCartInput(StrictModel):
    pass


class AddToCartInput(StrictModel):
    cart_id: str = Field(max_length=64)
    lines: list[CartLineInput] = Field(min_length=1, max_length=20)


class RemoveFromCartInput(StrictModel):
    cart_id: str = Field(max_length=64)
    variant_ids: list[str] = Field(min_length=1, max_length=20)


class UpdateCartLineInput(StrictModel):
    variant_id: str = Field(max_length=128)
    quantity: int = Field(ge=0, le=100)


class UpdateCartInput(StrictModel):
    cart_id: str = Field(max_length=64)
    lines: list[UpdateCartLineInput] = Field(min_length=1, max_length=20)


class CreateCheckoutInput(StrictModel):
    cart_id: str = Field(max_length=64)


class GetCheckoutInput(StrictModel):
    checkout_id: str = Field(max_length=64)


class RefreshCheckoutInput(StrictModel):
    checkout_id: str = Field(max_length=64)


class RequestPurchaseApprovalInput(StrictModel):
    checkout_id: str = Field(max_length=64)


class CompleteCheckoutInput(StrictModel):
    checkout_id: str = Field(max_length=64)


class GetOrderInput(StrictModel):
    order_id: str = Field(max_length=64)


class GetPaymentStatusInput(StrictModel):
    checkout_id: str = Field(max_length=64)


class GetOrderHistoryInput(StrictModel):
    limit: int = Field(default=50, ge=1, le=200)


class GetCustomerProfileInput(StrictModel):
    pass


class GetGrowthInsightsInput(StrictModel):
    window_days: int = Field(default=30, ge=1, le=180)


class GetCustomerSegmentsInput(StrictModel):
    pass


class ProposeCampaignInput(StrictModel):
    """target_segment fields are flattened onto this model rather than nested
    in a sub-object: a nested object renders as a JSON Schema $ref, which
    small local models (qwen2.5:7b) have been observed to mishandle in
    function-calling -- echoing back fragments of the schema definition
    itself (e.g. {"type": "array", "items": {...}}) instead of actual data.
    Flat scalar/list fields at the top level are far more reliably filled in.
    Deliberately still not a bare dict/Any field (see
    tests/security/test_tool_allowlist.py's ban on those): an agent may only
    narrow a campaign to specific Shopify customer ids or a minimum-orders
    threshold, nothing more."""

    # Literal, not a bare str: mcp/tools.py converts this straight into
    # CampaignType(args.campaign_type). An unconstrained string let an
    # invalid value (e.g. the model sending "discount" instead of
    # "loyalty_discount") reach that raw Enum() call as an unhandled
    # ValueError, crashing the request instead of failing as an ordinary,
    # loggable ValidationError at this boundary -- exactly the class of bug
    # this validation layer exists to prevent.
    campaign_type: Literal["loyalty_discount", "winback"]
    title: str = Field(max_length=255)
    rationale: str = Field(max_length=2000)
    target_customer_ids: list[str] | None = Field(default=None, max_length=500)
    target_min_orders: int | None = Field(default=None, ge=1, le=1000)
    discount_percent: Decimal | None = Field(default=None, gt=0, le=100)


class LaunchCampaignInput(StrictModel):
    campaign_id: str = Field(max_length=64)


class SeedSyntheticDataInput(StrictModel):
    order_count: int = Field(default=30, ge=1, le=200)


class ListApprovalsInput(StrictModel):
    # Literal, not a bare str, for the same reason as ProposeCampaignInput's
    # campaign_type: the handler maps this onto ApprovalStatus, and an
    # unconstrained string would reach that enum call as a raw ValueError.
    status: Literal["PENDING", "APPROVED", "REJECTED", "INVALIDATED"] | None = None
    limit: int = Field(default=50, ge=1, le=200)


class DecideApprovalInput(StrictModel):
    approval_id: str = Field(max_length=64)
    approve: bool


class GetPolicyInput(StrictModel):
    pass


class SupportAskInput(StrictModel):
    message: str = Field(min_length=1, max_length=2000)
    order_id: str | None = Field(default=None, max_length=64)
    idempotency_key: str | None = Field(default=None, max_length=128)


class CreateSupportTicketInput(StrictModel):
    message: str = Field(min_length=1, max_length=2000)
    subject: str | None = Field(default=None, max_length=255)
    intent: str | None = Field(default=None, max_length=50)
    order_id: str | None = Field(default=None, max_length=64)
    idempotency_key: str | None = Field(default=None, max_length=128)


class GetSupportTicketInput(StrictModel):
    ticket_id: str = Field(max_length=64)


class ListSupportTicketsInput(StrictModel):
    status: Literal["open", "in_progress", "resolved", "closed"] | None = None
    limit: int = Field(default=50, ge=1, le=200)


TOOL_INPUT_MODELS: dict[str, type[StrictModel]] = {
    "search_catalog": SearchCatalogInput,
    "get_product": GetProductInput,
    "get_inventory": GetInventoryInput,
    "create_cart": CreateCartInput,
    "get_cart": GetCartInput,
    "get_active_cart": GetActiveCartInput,
    "add_to_cart": AddToCartInput,
    "remove_from_cart": RemoveFromCartInput,
    "update_cart": UpdateCartInput,
    "create_checkout": CreateCheckoutInput,
    "get_checkout": GetCheckoutInput,
    "refresh_checkout": RefreshCheckoutInput,
    "request_purchase_approval": RequestPurchaseApprovalInput,
    "complete_checkout": CompleteCheckoutInput,
    "get_order": GetOrderInput,
    "get_payment_status": GetPaymentStatusInput,
    "get_order_history": GetOrderHistoryInput,
    "get_customer_profile": GetCustomerProfileInput,
    "get_growth_insights": GetGrowthInsightsInput,
    "get_customer_segments": GetCustomerSegmentsInput,
    "propose_campaign": ProposeCampaignInput,
    "launch_campaign": LaunchCampaignInput,
    "seed_synthetic_data": SeedSyntheticDataInput,
    "list_approvals": ListApprovalsInput,
    "decide_approval": DecideApprovalInput,
    "get_policy": GetPolicyInput,
    "support_ask": SupportAskInput,
    "create_support_ticket": CreateSupportTicketInput,
    "get_support_ticket": GetSupportTicketInput,
    "list_support_tickets": ListSupportTicketsInput,
}


def validate_tool_input(tool_name: str, raw_arguments: dict) -> StrictModel:
    """The single choke point every tool call must pass through. Unknown tool
    names raise ToolNotAllowedError (not a generic 404) so callers can
    distinguish "not on the allowlist" from "bad arguments" in audit logs."""
    model_cls = TOOL_INPUT_MODELS.get(tool_name)
    if model_cls is None:
        raise ToolNotAllowedError(f"tool {tool_name!r} is not in the allowlist", tool=tool_name)
    try:
        return model_cls.model_validate(raw_arguments)
    except Exception as exc:  # pydantic ValidationError
        raise ValidationError(f"invalid arguments for tool {tool_name!r}: {exc}", tool=tool_name) from exc
