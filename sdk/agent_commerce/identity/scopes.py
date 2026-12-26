"""Scope <-> tool requirement mapping. The single source of truth for which
Scope an MCP tool call requires, and the risk classification of that tool
(prompt.md s15). mcp/tools.py and policy/engine.py both import this instead of
hardcoding scope/risk pairs per tool.
"""
from __future__ import annotations

from dataclasses import dataclass

from agent_commerce.core.types import RiskLevel, Scope


@dataclass(frozen=True, slots=True)
class ToolMetadata:
    name: str
    scope: Scope
    risk: RiskLevel
    mutating: bool
    requires_policy_check: bool = False


TOOL_REGISTRY: dict[str, ToolMetadata] = {
    "search_catalog": ToolMetadata("search_catalog", Scope.CATALOG_READ, RiskLevel.READ, mutating=False),
    "get_product": ToolMetadata("get_product", Scope.CATALOG_READ, RiskLevel.READ, mutating=False),
    "get_inventory": ToolMetadata("get_inventory", Scope.INVENTORY_READ, RiskLevel.READ, mutating=False),
    "get_cart": ToolMetadata("get_cart", Scope.CART_READ, RiskLevel.READ, mutating=False),
    "get_active_cart": ToolMetadata("get_active_cart", Scope.CART_READ, RiskLevel.READ, mutating=False),
    "get_checkout": ToolMetadata("get_checkout", Scope.CART_READ, RiskLevel.READ, mutating=False),
    "get_order": ToolMetadata("get_order", Scope.ORDERS_READ, RiskLevel.READ, mutating=False),
    "get_payment_status": ToolMetadata("get_payment_status", Scope.ORDERS_READ, RiskLevel.READ, mutating=False),
    "get_customer_profile": ToolMetadata("get_customer_profile", Scope.PROFILE_READ, RiskLevel.READ, mutating=False),
    "get_order_history": ToolMetadata("get_order_history", Scope.ORDERS_READ, RiskLevel.READ, mutating=False),
    "create_cart": ToolMetadata("create_cart", Scope.CART_WRITE, RiskLevel.LOW_WRITE, mutating=True),
    "add_to_cart": ToolMetadata("add_to_cart", Scope.CART_WRITE, RiskLevel.LOW_WRITE, mutating=True),
    "remove_from_cart": ToolMetadata("remove_from_cart", Scope.CART_WRITE, RiskLevel.LOW_WRITE, mutating=True),
    "update_cart": ToolMetadata("update_cart", Scope.CART_WRITE, RiskLevel.LOW_WRITE, mutating=True),
    "create_checkout": ToolMetadata(
        "create_checkout", Scope.CHECKOUT_CREATE, RiskLevel.MONEY, mutating=True, requires_policy_check=False
    ),
    "refresh_checkout": ToolMetadata("refresh_checkout", Scope.CHECKOUT_CREATE, RiskLevel.LOW_WRITE, mutating=True),
    "request_purchase_approval": ToolMetadata(
        "request_purchase_approval", Scope.PAYMENT_REQUEST, RiskLevel.MONEY, mutating=True, requires_policy_check=True
    ),
    "complete_checkout": ToolMetadata(
        "complete_checkout", Scope.PAYMENT_REQUEST, RiskLevel.MONEY, mutating=True, requires_policy_check=True
    ),
    # Merchant-companion agent tools (admin-facing growth/revenue persona --
    # see agent/prompts.py:MERCHANT_COMPANION_SYSTEM_PROMPT and
    # commerce/growth.py). Distinct scopes from the shopper tools above so a
    # shopper-scoped grant can never reach these.
    "get_growth_insights": ToolMetadata("get_growth_insights", Scope.ANALYTICS_READ, RiskLevel.READ, mutating=False),
    "get_customer_segments": ToolMetadata("get_customer_segments", Scope.ANALYTICS_READ, RiskLevel.READ, mutating=False),
    "propose_campaign": ToolMetadata("propose_campaign", Scope.ANALYTICS_READ, RiskLevel.LOW_WRITE, mutating=True),
    "launch_campaign": ToolMetadata("launch_campaign", Scope.CAMPAIGN_WRITE, RiskLevel.HIGH_WRITE, mutating=True),
    "seed_synthetic_data": ToolMetadata("seed_synthetic_data", Scope.DATA_SEED_WRITE, RiskLevel.HIGH_WRITE, mutating=True),
    # Approval visibility + decision from an external MCP client (Claude,
    # ChatGPT). list_approvals/get_policy are read-only and scoped to the
    # caller's own user_id. decide_approval is classified MONEY: it is the
    # step that unblocks a payment, and Scope.APPROVAL_DECIDE is deliberately
    # never in a default grant (see core/types.py for why).
    "list_approvals": ToolMetadata("list_approvals", Scope.APPROVAL_READ, RiskLevel.READ, mutating=False),
    "get_policy": ToolMetadata("get_policy", Scope.APPROVAL_READ, RiskLevel.READ, mutating=False),
    "decide_approval": ToolMetadata(
        "decide_approval", Scope.APPROVAL_DECIDE, RiskLevel.MONEY, mutating=True, requires_policy_check=True
    ),
    # Customer-support agent tools (support/ package). support_ask is LOW_WRITE
    # + mutating because an ESCALATE outcome persists a ticket when the grant
    # also holds support:write (support/service.py) -- support:read alone can
    # ask and read tickets but never creates one. Scopes are disjoint from the
    # shopper set: a support grant can never reach a MONEY tool, and a shopper
    # grant can never reach these.
    "support_ask": ToolMetadata("support_ask", Scope.SUPPORT_READ, RiskLevel.LOW_WRITE, mutating=True),
    "create_support_ticket": ToolMetadata(
        "create_support_ticket", Scope.SUPPORT_WRITE, RiskLevel.LOW_WRITE, mutating=True
    ),
    "get_support_ticket": ToolMetadata("get_support_ticket", Scope.SUPPORT_READ, RiskLevel.READ, mutating=False),
    "list_support_tickets": ToolMetadata(
        "list_support_tickets", Scope.SUPPORT_READ, RiskLevel.READ, mutating=False
    ),
}


def get_tool_metadata(tool_name: str) -> ToolMetadata:
    from agent_commerce.core.errors import ToolNotAllowedError

    meta = TOOL_REGISTRY.get(tool_name)
    if meta is None:
        raise ToolNotAllowedError(f"tool {tool_name!r} is not in the allowlist", tool=tool_name)
    return meta
