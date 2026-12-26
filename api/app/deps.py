"""FastAPI dependency providers.

Two distinct identity mechanisms, matching prompt.md s16 (never treat LLM/agent
identity as the user identity):

  - `current_user`: the human dashboard user, resolved from a signed session
    cookie (itsdangerous). Used by merchants/agents/policies/approvals/audit
    routes -- the merchant-facing control plane.
  - `current_request_context`: an agent's resolved RequestContext, from a
    bearer token via identity.grants.resolve_request_context. Used only by the
    MCP transport and any REST endpoint that acts on behalf of an agent grant.

Never accept a client-supplied user_id/agent_id/merchant_id header as identity.
"""
from __future__ import annotations

import uuid
from collections.abc import AsyncIterator

from agent_commerce.config import AppConfig, get_config
from agent_commerce.core.errors import AgentCommerceError, AuthorizationError
from agent_commerce.core.ports import RazorpayPort, ShopifyPort
from agent_commerce.core.types import RequestContext, UserRole
from agent_commerce.db.base import get_session_factory
from agent_commerce.identity.grants import resolve_request_context
from agent_commerce.identity.users import get_user
from fastapi import Cookie, Depends, Header, HTTPException, Request, status
from itsdangerous import BadSignature, URLSafeTimedSerializer
from sqlalchemy.ext.asyncio import AsyncSession

SESSION_COOKIE_NAME = "acs_session"


def get_app_config() -> AppConfig:
    return get_config()


async def get_db(config: AppConfig = Depends(get_app_config)) -> AsyncIterator[AsyncSession]:
    factory = get_session_factory()
    async with factory() as session:
        try:
            yield session
            await session.commit()
        except Exception:
            await session.rollback()
            raise


def _serializer(config: AppConfig) -> URLSafeTimedSerializer:
    return URLSafeTimedSerializer(config.secret_key, salt="acs-dashboard-session")


def create_session_cookie_value(user_id: str, config: AppConfig) -> str:
    return _serializer(config).dumps({"user_id": user_id})


async def current_user(
    session: AsyncSession = Depends(get_db),
    config: AppConfig = Depends(get_app_config),
    acs_session: str | None = Cookie(default=None),
):
    if acs_session is None:
        raise HTTPException(status.HTTP_401_UNAUTHORIZED, "not authenticated")
    try:
        data = _serializer(config).loads(acs_session, max_age=60 * 60 * 24 * 14)
    except BadSignature as exc:
        raise HTTPException(status.HTTP_401_UNAUTHORIZED, "invalid session") from exc
    try:
        return await get_user(session, data["user_id"])
    except AgentCommerceError as exc:
        raise HTTPException(status.HTTP_401_UNAUTHORIZED, str(exc)) from exc


async def current_admin(user=Depends(current_user)):
    """Like `current_user`, but 403s anyone who is not an admin.

    Layered on top of `current_user` rather than replacing it: most routes
    legitimately serve both roles (a customer reads their own approvals and
    transactions), so only the store-operator routes take this dependency.

    The role is read from the User row the session cookie resolves to -- never
    from a header or request body, so a customer cannot self-promote.
    """
    if user.role != UserRole.ADMIN:
        raise HTTPException(
            status.HTTP_403_FORBIDDEN,
            "this action requires an admin account",
        )
    return user


def new_request_id() -> str:
    return f"req_{uuid.uuid4().hex}"


async def current_request_context(
    request: Request,
    session: AsyncSession = Depends(get_db),
    authorization: str | None = Header(default=None),
) -> RequestContext:
    """Resolves an agent's bearer token (Authorization: Bearer <token>) to a
    trusted RequestContext. This is the ONLY identity mechanism the MCP/agent
    REST surface accepts -- there is no header that lets a caller assert its
    own user_id/agent_id/merchant_id (prompt.md s16/s34)."""
    if authorization is None or not authorization.lower().startswith("bearer "):
        raise HTTPException(status.HTTP_401_UNAUTHORIZED, "missing bearer token")
    token = authorization.split(" ", 1)[1].strip()
    try:
        return await resolve_request_context(
            session, session_token=token, request_id=new_request_id()
        )
    except AuthorizationError as exc:
        raise HTTPException(status.HTTP_401_UNAUTHORIZED, str(exc)) from exc


def get_shopify_port(config: AppConfig = Depends(get_app_config)) -> ShopifyPort:
    from agent_commerce.shopify.factory import build_shopify_client

    return build_shopify_client(config.shopify)


def get_razorpay_port(config: AppConfig = Depends(get_app_config)) -> RazorpayPort:
    from agent_commerce.razorpay.factory import build_razorpay_client

    return build_razorpay_client(config.razorpay)
