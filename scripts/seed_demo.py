"""One-shot demo setup: creates a user, merchant, policy, agent, and grant, then
prints a ready-to-use MCP bearer token.

    python scripts/seed_demo.py

Everything it creates is real: a real row per entity in Postgres, a real catalog
sync through whichever ShopifyPort is active (the real Admin API when SHOPIFY_*
env vars are set, otherwise the dynamic demo catalog), and a real bearer token
whose SHA-256 hash is what gets stored. Nothing is stubbed or faked.

The printed token is the only time it is visible -- identity/grants.py stores
only its hash, so it cannot be recovered afterwards.
"""
from __future__ import annotations

import argparse
import asyncio
import sys
from decimal import Decimal

# Must precede the agent_commerce import chain on Windows: psycopg's async mode
# requires a SelectorEventLoop (agent_commerce/__init__.py sets this too, but
# being explicit here keeps the script correct if run before that import).
if sys.platform == "win32":
    asyncio.set_event_loop_policy(asyncio.WindowsSelectorEventLoopPolicy())

from agent_commerce.commerce.catalog import upsert_product_projection  # noqa: E402
from agent_commerce.config import get_config  # noqa: E402
from agent_commerce.core.types import AgentKind, MerchantStatus, Scope  # noqa: E402
from agent_commerce.db.base import get_session_factory  # noqa: E402
from agent_commerce.db.models import Merchant  # noqa: E402
from agent_commerce.identity.agents import create_agent, create_grant  # noqa: E402
from agent_commerce.identity.auth import hash_password  # noqa: E402
from agent_commerce.identity.grants import create_agent_session  # noqa: E402
from agent_commerce.identity.users import create_user, get_user_by_email  # noqa: E402
from agent_commerce.policy.versioning import create_initial_policy  # noqa: E402
from agent_commerce.shopify.factory import build_shopify_client  # noqa: E402

DEMO_EMAIL = "demo@agentcommerce.local"
DEMO_PASSWORD = "demo-password-12345"


async def seed(*, email: str, password: str, reset_policy: bool) -> None:
    config = get_config()
    factory = get_session_factory()

    async with factory() as session:
        user = await get_user_by_email(session, email)
        if user is None:
            user = await create_user(
                session, email=email, display_name="Demo User", password_hash=hash_password(password)
            )
            print(f"created user      {user.id}  ({email})")
        else:
            print(f"reusing user      {user.id}  ({email})")

        merchant = Merchant(
            owner_user_id=user.id,
            name="Demo Store",
            status=MerchantStatus.ACTIVE,
            shopify_shop_domain=None,  # runtime credentials come from env (see ARCHITECTURE.md)
        )
        session.add(merchant)
        await session.flush()
        print(f"created merchant  {merchant.id}")

        # Policy matching prompt.md s41's worked example.
        try:
            policy = await create_initial_policy(
                session,
                user_id=user.id,
                max_transaction_amount=Decimal("5000"),
                daily_spend_limit=Decimal("15000"),
                approval_threshold=Decimal("2000"),
                allowed_categories=[],
                blocked_categories=[],
                require_approval_for_new_merchant=False,
            )
            print(f"created policy    v{policy.version}  (max 5000 / daily 15000 / approval above 2000)")
        except Exception as exc:  # already exists -- fine for a re-run
            if not reset_policy:
                print(f"policy exists     (skipped: {type(exc).__name__})")

        agent = await create_agent(session, user_id=user.id, name="Demo Shopping Agent")
        grant = await create_grant(
            session,
            user_id=user.id,
            agent_id=agent.id,
            merchant_id=merchant.id,
            scopes=list(Scope),  # full scope set for the demo
        )
        _record, token = await create_agent_session(session, agent_grant_id=grant.id)
        print(f"created agent     {agent.id}")
        print(f"created grant     {grant.id}")

        # Customer-support agent (support/ package): its own grant with ONLY
        # the support scopes (+ orders:read so support_ask can attach verified
        # order facts after the ownership check) -- deliberately disjoint from
        # the shopper token above: this token can never move money.
        support_agent = await create_agent(
            session, user_id=user.id, name="Demo Support Agent", kind=AgentKind.SUPPORT
        )
        support_grant = await create_grant(
            session,
            user_id=user.id,
            agent_id=support_agent.id,
            merchant_id=merchant.id,
            scopes=[Scope.SUPPORT_READ, Scope.SUPPORT_WRITE, Scope.ORDERS_READ],
        )
        _support_record, support_token = await create_agent_session(session, agent_grant_id=support_grant.id)
        print(f"created support   {support_agent.id}")

        # Real catalog sync through the active port.
        shopify = build_shopify_client(config.shopify)
        source = "real Shopify Admin API" if config.shopify.is_configured else "demo catalog (no SHOPIFY_* env vars)"
        dtos = await shopify.search_products(limit=250)
        variants = 0
        for dto in dtos:
            product = await upsert_product_projection(session, merchant_id=merchant.id, dto=dto)
            variants += len(product.variants)
        print(f"synced catalog    {len(dtos)} products / {variants} variants  from {source}")

        await session.commit()

    print("\n" + "=" * 68)
    print("MCP bearer token (shown once -- only its hash is stored):")
    print(f"\n  {token}\n")
    print("Connect any MCP client with:")
    print("  URL:    http://localhost:8000/mcp")
    print(f"  Header: Authorization: Bearer {token}")
    print("\nSupport-agent MCP bearer token (support:read/support:write/orders:read only):")
    print(f"\n  {support_token}\n")
    print("Try it: call support_ask {'message': 'Where is my order?'}, or chat with the")
    print("support agent on the dashboard after assigning it to a customer.")
    print("\nDashboard login:")
    print(f"  {email} / {password}")
    print("=" * 68)


def main() -> None:
    parser = argparse.ArgumentParser(description="Seed a complete demo setup and print an MCP token")
    parser.add_argument("--email", default=DEMO_EMAIL)
    parser.add_argument("--password", default=DEMO_PASSWORD)
    parser.add_argument("--reset-policy", action="store_true", help="don't warn when a policy already exists")
    args = parser.parse_args()
    asyncio.run(seed(email=args.email, password=args.password, reset_policy=args.reset_policy))


if __name__ == "__main__":
    main()
