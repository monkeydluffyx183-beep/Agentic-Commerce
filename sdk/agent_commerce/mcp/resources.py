"""Read-only MCP resources (prompt.md s35): context an agent can read without a
tool call. Every resource here still resolves identity from the request's
bearer token and enforces ownership exactly like a tool -- there is no
"global merchant context" exposed (prompt.md s34).

URIs:
    merchant://catalog        -- first page of the connected merchant's catalog
    merchant://policies       -- the active policy's limits (not the user's PII)
    user://orders/{order_id}  -- a single order, ownership-checked
    checkout://{checkout_id}  -- a single checkout, ownership-checked
    transaction://{checkout_id} -- checkout + its audit timeline
"""
from __future__ import annotations

import json

from sqlalchemy.ext.asyncio import AsyncSession

from agent_commerce.audit.ledger import list_for_transaction
from agent_commerce.commerce import catalog as catalog_svc
from agent_commerce.commerce import checkout as checkout_svc
from agent_commerce.commerce import orders as orders_svc
from agent_commerce.core.ports import ShopifyPort
from agent_commerce.core.types import RequestContext, Scope, money_str
from agent_commerce.identity.grants import require_scope
from agent_commerce.policy.engine import get_active_policy
from agent_commerce.support import service as support_svc


def _json(payload: object) -> str:
    return json.dumps(payload, default=str)


async def read_merchant_catalog(session: AsyncSession, shopify: ShopifyPort, ctx: RequestContext) -> str:
    require_scope(ctx, Scope.CATALOG_READ)
    products = await catalog_svc.search_catalog(session, shopify, merchant_id=ctx.merchant_id, limit=50)
    return _json({"merchant_id": ctx.merchant_id, "products": products})


async def read_merchant_policies(session: AsyncSession, ctx: RequestContext) -> str:
    policy = await get_active_policy(session, ctx.user_id)
    return _json(
        {
            "policy_version": policy.version,
            "max_transaction_amount": money_str(policy.max_transaction_amount),
            "daily_spend_limit": money_str(policy.daily_spend_limit),
            "approval_threshold": money_str(policy.approval_threshold),
            "allowed_categories": policy.allowed_categories,
            "blocked_categories": policy.blocked_categories,
        }
    )


async def read_user_order(session: AsyncSession, ctx: RequestContext, order_id: str) -> str:
    order = await orders_svc.get_order(session, ctx, order_id=order_id)
    return _json(
        {
            "order_id": order.id,
            "status": order.status.value,
            "total_amount": money_str(order.total_amount),
            "currency": order.currency,
            "shopify_order_id": order.shopify_order_id,
        }
    )


async def read_checkout(session: AsyncSession, ctx: RequestContext, checkout_id: str) -> str:
    checkout = await checkout_svc.get_checkout(session, ctx, checkout_id=checkout_id)
    return _json(
        {
            "checkout_id": checkout.id,
            "status": checkout.status.value,
            "total_amount": money_str(checkout.total_amount),
            "currency": checkout.currency,
            "fingerprint": checkout.fingerprint,
        }
    )


async def read_transaction(session: AsyncSession, ctx: RequestContext, checkout_id: str) -> str:
    checkout = await checkout_svc.get_checkout(session, ctx, checkout_id=checkout_id)
    events = await list_for_transaction(session, resource_id=checkout_id)
    return _json(
        {
            "checkout_id": checkout.id,
            "status": checkout.status.value,
            "total_amount": money_str(checkout.total_amount),
            "currency": checkout.currency,
            "timeline": [
                {"action": e.action, "result": e.result, "timestamp": e.timestamp.isoformat()} for e in events
            ],
        }
    )


async def read_support_tickets(session: AsyncSession, ctx: RequestContext) -> str:
    """support://tickets -- the caller's own tickets (support:read)."""
    tickets = await support_svc.list_support_tickets(session, ctx, limit=50)
    return _json({"tickets": tickets, "count": len(tickets)})


async def read_support_ticket(session: AsyncSession, ctx: RequestContext, ticket_id: str) -> str:
    """support://tickets/{ticket_id} -- one own ticket, ownership-checked."""
    ticket = await support_svc.get_support_ticket(session, ctx, ticket_id=ticket_id)
    return _json(ticket)
