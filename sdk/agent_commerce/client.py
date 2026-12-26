"""Public SDK facade (prompt.md s61).

    from agent_commerce import AgentCommerce

    commerce = AgentCommerce(session=session, shopify=shopify, razorpay=razorpay, ctx=ctx)
    await commerce.catalog.search(query="hoodie", max_price=Decimal("2000"))
    await commerce.cart.create(lines=[{"variant_id": "...", "quantity": 1}])
    await commerce.checkout.create(cart_id=cart["cart_id"])
    await commerce.policy.evaluate(checkout_id=checkout["checkout_id"])
    await commerce.audit.get(resource_id=checkout["checkout_id"])

Every mutating or MONEY-classified action this facade exposes
(catalog/cart/checkout/order methods) routes through mcp.tools.execute_tool --
the exact dispatcher a real MCP client call from an agent goes through
(input validation, scope check, commerce/policy/razorpay/audit orchestration,
idempotency). This is deliberate: prompt.md s61 requires "business logic must
exist in one place," and the surest way to guarantee this SDK facade and the
MCP transport server (mcp/server.py) never diverge in behavior is to have
both call the identical execution path, rather than maintaining a second copy
of that orchestration here. That duplication-avoidance is not theoretical --
several real bugs found during this build (idempotency-key construction,
audit resource_id conventions, retry-after-failure handling) were exactly the
kind of subtle drift that happens when the same sequencing is implemented
twice.

Only the read-only, side-effect-free convenience methods (PolicyFacade.evaluate,
AuditFacade.get) call commerce/policy/audit modules directly, since there is
no corresponding MCP tool for "peek at a decision without recording one" or
"list raw audit rows" -- there is no orchestration sequence to risk duplicating
in those two cases, just a pure read.

The caller owns the AsyncSession's transaction lifecycle (commit/rollback) --
this facade never calls session.commit() itself, matching every other entry
point in the codebase (api/app/deps.py, mcp/server.py).
"""
from __future__ import annotations

from decimal import Decimal
from typing import Any

from sqlalchemy.ext.asyncio import AsyncSession

from agent_commerce.config import AppConfig, get_config
from agent_commerce.core.ports import RazorpayPort, ShopifyPort
from agent_commerce.core.types import RequestContext


class _ToolCaller:
    """Shared plumbing for every mutating facade sub-namespace: binds
    session/shopify/razorpay/config/ctx once (at AgentCommerce construction)
    and calls mcp.tools.execute_tool for a named tool with those bound values."""

    def __init__(self, client: AgentCommerce) -> None:
        self._client = client

    async def _call(self, tool_name: str, **raw_arguments: Any) -> dict:
        from agent_commerce.mcp.tools import execute_tool

        return await execute_tool(
            self._client.session,
            shopify=self._client.shopify,
            razorpay=self._client.razorpay,
            config=self._client.config,
            ctx=self._client.ctx,
            tool_name=tool_name,
            raw_arguments=raw_arguments,
        )


class SupportFacade(_ToolCaller):
    """Customer-support namespace (support/ package), via the same dispatcher.

    Requires support:read for ask/get/list and support:write to raise tickets
    -- the execute_tool scope check enforces it, identical to a real MCP call
    from a support agent. chat personas drive this through their LLM tool
    loop; direct SDK users call it here."""

    async def ask(
        self,
        *,
        message: str,
        order_id: str | None = None,
        idempotency_key: str | None = None,
    ) -> dict:
        return await self._call(
            "support_ask", message=message, order_id=order_id, idempotency_key=idempotency_key
        )

    async def create_ticket(
        self,
        *,
        message: str,
        subject: str | None = None,
        intent: str | None = None,
        order_id: str | None = None,
        idempotency_key: str | None = None,
    ) -> dict:
        return await self._call(
            "create_support_ticket",
            message=message,
            subject=subject,
            intent=intent,
            order_id=order_id,
            idempotency_key=idempotency_key,
        )

    async def get_ticket(self, *, ticket_id: str) -> dict:
        return await self._call("get_support_ticket", ticket_id=ticket_id)

    async def list_tickets(self, *, status: str | None = None, limit: int = 50) -> dict:
        return await self._call("list_support_tickets", status=status, limit=limit)


class CatalogFacade(_ToolCaller):
    async def search(
        self,
        *,
        query: str | None = None,
        category: str | None = None,
        max_price: Decimal | None = None,
        limit: int = 20,
    ) -> dict:
        args: dict[str, Any] = {"limit": limit}
        if query is not None:
            args["query"] = query
        if category is not None:
            args["category"] = category
        if max_price is not None:
            args["max_price"] = max_price
        return await self._call("search_catalog", **args)

    async def get(self, product_id: str) -> dict:
        return await self._call("get_product", product_id=product_id)

    async def get_inventory(self, variant_id: str) -> dict:
        return await self._call("get_inventory", variant_id=variant_id)


class CartFacade(_ToolCaller):
    async def create(self, *, lines: list[dict]) -> dict:
        return await self._call("create_cart", lines=lines)

    async def get(self, cart_id: str) -> dict:
        return await self._call("get_cart", cart_id=cart_id)

    async def add(self, *, cart_id: str, lines: list[dict]) -> dict:
        return await self._call("add_to_cart", cart_id=cart_id, lines=lines)

    async def remove(self, *, cart_id: str, variant_ids: list[str]) -> dict:
        return await self._call("remove_from_cart", cart_id=cart_id, variant_ids=variant_ids)

    async def update(self, *, cart_id: str, lines: list[dict]) -> dict:
        return await self._call("update_cart", cart_id=cart_id, lines=lines)


class CheckoutFacade(_ToolCaller):
    async def create(self, *, cart_id: str) -> dict:
        return await self._call("create_checkout", cart_id=cart_id)

    async def get(self, checkout_id: str) -> dict:
        return await self._call("get_checkout", checkout_id=checkout_id)

    async def refresh(self, checkout_id: str) -> dict:
        return await self._call("refresh_checkout", checkout_id=checkout_id)

    async def request_approval(self, checkout_id: str) -> dict:
        return await self._call("request_purchase_approval", checkout_id=checkout_id)

    async def complete(self, checkout_id: str) -> dict:
        """Attempts payment via Razorpay for an APPROVED checkout. The ONLY
        method on this facade that can move money -- see
        mcp/tools.py:_h_complete_checkout for the idempotency, retry-after-
        failure, and fingerprint-reverification guarantees this delegates to."""
        return await self._call("complete_checkout", checkout_id=checkout_id)


class OrderFacade(_ToolCaller):
    async def get(self, order_id: str) -> dict:
        return await self._call("get_order", order_id=order_id)

    async def history(self, *, limit: int = 50) -> dict:
        return await self._call("get_order_history", limit=limit)

    async def get_payment_status(self, checkout_id: str) -> dict:
        return await self._call("get_payment_status", checkout_id=checkout_id)


class PolicyFacade:
    """Read-only -- see module docstring for why this bypasses execute_tool."""

    def __init__(self, client: AgentCommerce) -> None:
        self._client = client

    async def evaluate(self, checkout_id: str) -> dict:
        from agent_commerce.audit.decisions import build_decision_record
        from agent_commerce.commerce.checkout import get_checkout
        from agent_commerce.policy.engine import evaluate_checkout

        ctx = self._client.ctx
        checkout = await get_checkout(self._client.session, ctx, checkout_id=checkout_id)
        result = await evaluate_checkout(
            self._client.session,
            checkout=checkout,
            agent_id=ctx.agent_id,
            agent_grant_id=ctx.agent_grant_id,
            scopes=tuple(s.value for s in ctx.scopes),
        )
        return build_decision_record(
            result=result, action="policy.evaluate", amount=checkout.total_amount, currency=checkout.currency
        )


class AuditFacade:
    """Read-only -- see module docstring for why this bypasses execute_tool."""

    def __init__(self, client: AgentCommerce) -> None:
        self._client = client

    async def get(
        self,
        *,
        resource_id: str | None = None,
        user_id: str | None = None,
        merchant_id: str | None = None,
        limit: int = 100,
    ) -> list[dict]:
        from agent_commerce.audit import ledger

        session = self._client.session
        if resource_id is not None:
            events = await ledger.list_for_transaction(session, resource_id=resource_id)
        elif merchant_id is not None:
            events = await ledger.list_for_merchant(session, merchant_id=merchant_id, limit=limit)
        else:
            target_user_id = user_id or self._client.ctx.user_id
            events = await ledger.list_for_user(session, user_id=target_user_id, limit=limit)
        return [
            {
                "id": e.id,
                "timestamp": e.timestamp.isoformat(),
                "action": e.action,
                "resource_type": e.resource_type,
                "resource_id": e.resource_id,
                "result": e.result,
                "policy_decision": e.policy_decision,
                "failure_reason": e.failure_reason,
            }
            for e in events
        ]


class AgentCommerce:
    """The SDK entrypoint (prompt.md s61).

    Construct one per request with a resolved identity (RequestContext) and
    the Shopify/Razorpay ports to use -- typically the same objects a REST
    route or the MCP server builds via api/app/deps.py / mcp/server.py and
    shopify/factory.py + razorpay/factory.py. This class does not resolve
    identity itself and does not decide which ShopifyPort/RazorpayPort
    implementation to use -- see identity/grants.py:resolve_request_context
    and the two factory modules for those decisions.
    """

    def __init__(
        self,
        *,
        session: AsyncSession,
        shopify: ShopifyPort,
        razorpay: RazorpayPort,
        ctx: RequestContext,
        config: AppConfig | None = None,
    ) -> None:
        self.session = session
        self.shopify = shopify
        self.razorpay = razorpay
        self.ctx = ctx
        self.config = config or get_config()

        self.support = SupportFacade(self)
        self.catalog = CatalogFacade(self)
        self.cart = CartFacade(self)
        self.checkout = CheckoutFacade(self)
        self.order = OrderFacade(self)
        self.policy = PolicyFacade(self)
        self.audit = AuditFacade(self)
