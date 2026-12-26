"""Shared pytest fixtures for the whole test suite.

`db_session` gives every test a real async Postgres session against the
agent_commerce_test database, wrapped in a transaction that's rolled back at
teardown -- tests never leak state into each other. `identity_factory` builds a
fully wired User/Agent/AgentGrant/Policy/AgentSession chain plus a ready-to-use
RequestContext, since nearly every commerce/mcp test needs one.

Tests that need Shopify/Razorpay talk to the fakes in tests/fakes.py by default.
Real-credential tests (tests/shopify, tests/razorpay, tests/ai, tests/e2e) skip
themselves via pytest.importorskip / explicit env checks rather than failing
the whole suite when credentials are absent (prompt.md s47/s48/s72).
"""
from __future__ import annotations

import os
import sys
import uuid
from decimal import Decimal
from pathlib import Path

import pytest
import pytest_asyncio

sys.path.insert(0, str(Path(__file__).resolve().parent))

os.environ.setdefault(
    "DATABASE_URL", "postgresql+psycopg://postgres:postgres@localhost:5432/agent_commerce_test"
)
os.environ.setdefault("OLLAMA_MODEL", "qwen2.5:7b")
os.environ.setdefault("APP_SECRET_KEY", "test-secret-key")

import agent_commerce  # noqa: E402  (applies Windows event loop policy)
from agent_commerce.db.base import Base, get_engine, reset_engine_cache  # noqa: E402
from agent_commerce.core.types import AgentGrantStatus, RequestContext, Scope  # noqa: E402
from agent_commerce.db.models import (  # noqa: E402
    Agent,
    AgentGrant,
    AgentSession,
    Merchant,
    Policy,
    User,
)
from agent_commerce.identity.grants import generate_session_token, _hash_token  # noqa: E402
from tests.fakes import FakeRazorpayClient, FakeShopifyClient  # noqa: E402


@pytest_asyncio.fixture(scope="session")
async def _engine():
    reset_engine_cache()
    engine = get_engine()
    yield engine
    await engine.dispose()


@pytest_asyncio.fixture
async def db_session(_engine):
    from sqlalchemy.ext.asyncio import AsyncSession

    async with _engine.connect() as conn:
        trans = await conn.begin()
        async with AsyncSession(bind=conn, expire_on_commit=False) as session:
            yield session
        await trans.rollback()


@pytest.fixture
def fake_shopify() -> FakeShopifyClient:
    return FakeShopifyClient()


@pytest.fixture
def fake_razorpay() -> FakeRazorpayClient:
    return FakeRazorpayClient()


class IdentityFactory:
    """Builds a full user/agent/grant/policy/session chain in one call so tests
    can get a RequestContext without repeating six lines of setup."""

    def __init__(self, session):
        self.session = session

    async def create_merchant(self, *, owner_user_id: str, name: str = "Test Store") -> Merchant:
        merchant = Merchant(owner_user_id=owner_user_id, name=name, status="active")
        self.session.add(merchant)
        await self.session.flush()
        return merchant

    async def create_policy(
        self,
        *,
        user_id: str,
        version: int = 1,
        max_transaction_amount: Decimal = Decimal("5000"),
        daily_spend_limit: Decimal = Decimal("15000"),
        approval_threshold: Decimal = Decimal("2000"),
        allowed_categories: list[str] | None = None,
        blocked_categories: list[str] | None = None,
        require_approval_for_new_merchant: bool = False,
    ) -> Policy:
        policy = Policy(
            user_id=user_id,
            version=version,
            is_active=True,
            max_transaction_amount=max_transaction_amount,
            daily_spend_limit=daily_spend_limit,
            approval_threshold=approval_threshold,
            allowed_categories=allowed_categories or ["electronics", "clothing", "books"],
            blocked_categories=blocked_categories or [],
            require_approval_for_new_merchant=require_approval_for_new_merchant,
        )
        self.session.add(policy)
        await self.session.flush()
        return policy

    async def build_context(
        self,
        *,
        merchant: Merchant | None = None,
        scopes: list[Scope] | None = None,
        policy_kwargs: dict | None = None,
        grant_kwargs: dict | None = None,
    ) -> RequestContext:
        user = User(email=f"user-{uuid.uuid4().hex[:8]}@example.com", display_name="Test User")
        self.session.add(user)
        await self.session.flush()

        merchant = merchant or await self.create_merchant(owner_user_id=user.id)
        await self.create_policy(user_id=user.id, **(policy_kwargs or {}))

        agent = Agent(user_id=user.id, name="Test Agent")
        self.session.add(agent)
        await self.session.flush()

        scopes = scopes or [
            Scope.CATALOG_READ,
            Scope.INVENTORY_READ,
            Scope.CART_WRITE,
            Scope.CART_READ,
            Scope.ORDERS_READ,
            Scope.CHECKOUT_CREATE,
            Scope.PAYMENT_REQUEST,
        ]
        grant = AgentGrant(
            user_id=user.id,
            agent_id=agent.id,
            merchant_id=merchant.id,
            scopes=[s.value for s in scopes],
            status=AgentGrantStatus.ACTIVE,
            **(grant_kwargs or {}),
        )
        self.session.add(grant)
        await self.session.flush()

        token = generate_session_token()
        agent_session = AgentSession(agent_grant_id=grant.id, token_hash=_hash_token(token))
        self.session.add(agent_session)
        await self.session.flush()

        self.last_bearer_token = token
        return RequestContext(
            user_id=user.id,
            agent_id=agent.id,
            merchant_id=merchant.id,
            agent_grant_id=grant.id,
            scopes=frozenset(scopes),
            session_id=agent_session.id,
            request_id=f"req-{uuid.uuid4().hex[:8]}",
        )

    async def build_context_with_token(self, **kwargs) -> tuple[RequestContext, str]:
        """Like build_context, but also returns the raw bearer token -- for tests
        that go through real HTTP/MCP transport (api/app or mcp/server) rather
        than calling SDK functions directly with a RequestContext."""
        ctx = await self.build_context(**kwargs)
        return ctx, self.last_bearer_token


@pytest.fixture
def identity_factory(db_session) -> IdentityFactory:
    return IdentityFactory(db_session)
