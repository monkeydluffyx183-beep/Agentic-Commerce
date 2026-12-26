"""Dashboard authentication (human users, not agents) -- prompt.md s16's
"never treat agent identity as user identity" boundary.

Two roles share one login form (see core/types.py:UserRole). The role is a
property of the account, decided at registration and stored on the User row --
it is never read from the request body or chosen on a login screen, because a
self-selected role would be a trivially bypassable security boundary.

Role assignment: the first account to register becomes ADMIN (someone has to be
able to configure the store), everyone after is a CUSTOMER.

Sets/clears the `acs_session` signed cookie via api/app/deps.py. Passwords are
bcrypt-hashed by identity/auth.py; the raw password is never stored or logged.
"""
from __future__ import annotations

import logging
from decimal import Decimal

from agent_commerce.config import AppConfig
from agent_commerce.core.errors import AgentCommerceError, AuthorizationError, ValidationError
from agent_commerce.core.ports import ShopifyPort
from agent_commerce.core.types import UserRole
from agent_commerce.db.models import Policy, User
from agent_commerce.identity.auth import hash_password, require_password_match
from agent_commerce.identity.users import create_user, get_user_by_email
from agent_commerce.policy.versioning import create_initial_policy
from fastapi import APIRouter, Depends, Response
from pydantic import BaseModel, Field
from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from api.app.deps import (
    SESSION_COOKIE_NAME,
    create_session_cookie_value,
    current_user,
    get_app_config,
    get_db,
    get_shopify_port,
)

logger = logging.getLogger(__name__)

router = APIRouter()

_COOKIE_MAX_AGE = 60 * 60 * 24 * 14  # 14 days, matching deps.current_user's max_age

# Defaults for a new customer's spending policy, from prompt.md s41's worked
# example. Used only when there is no admin policy to inherit from.
_DEFAULT_MAX_TRANSACTION = Decimal("5000")
_DEFAULT_DAILY_LIMIT = Decimal("15000")
_DEFAULT_APPROVAL_THRESHOLD = Decimal("2000")


class RegisterRequest(BaseModel):
    # Deliberately `str`, not EmailStr: pydantic's EmailStr requires the
    # optional `email-validator` package, which is not a dependency here.
    # Note there is no `role` field -- see the module docstring.
    email: str = Field(min_length=3, max_length=255)
    password: str = Field(min_length=8, max_length=200)
    display_name: str | None = Field(default=None, max_length=255)


class LoginRequest(BaseModel):
    email: str = Field(min_length=3, max_length=255)
    password: str = Field(min_length=1, max_length=200)


def _set_cookie(response: Response, user_id: str, config: AppConfig) -> None:
    response.set_cookie(
        SESSION_COOKIE_NAME,
        create_session_cookie_value(user_id, config),
        max_age=_COOKIE_MAX_AGE,
        httponly=True,
        samesite="lax",
        secure=config.is_production,
    )


def _user_payload(user: User) -> dict:
    return {
        "user_id": user.id,
        "email": user.email,
        "display_name": user.display_name,
        # The frontend branches its navigation on this.
        "role": user.role.value,
        "shopify_customer_id": user.shopify_customer_id,
    }


async def _seed_customer_policy(db: AsyncSession, user: User) -> None:
    """Give a new customer their own spending policy.

    Required, not a nicety: policy/engine.py:get_active_policy raises
    NotFoundError when a user has no active Policy, and evaluate_checkout runs
    on `checkout.user_id` -- which is the customer. Without this row, every
    checkout a customer attempts would fail before policy could even be applied.

    Limits are inherited from an admin's active policy when one exists, so the
    store operator's configured ceiling is what new shoppers get, rather than a
    hardcoded number that silently disagrees with it.
    """
    admin_policy = await db.scalar(
        select(Policy)
        .join(User, User.id == Policy.user_id)
        .where(User.role == UserRole.ADMIN, Policy.is_active.is_(True))
        .order_by(Policy.created_at.desc())
    )
    await create_initial_policy(
        db,
        user_id=user.id,
        max_transaction_amount=(
            admin_policy.max_transaction_amount if admin_policy else _DEFAULT_MAX_TRANSACTION
        ),
        daily_spend_limit=(
            admin_policy.daily_spend_limit if admin_policy else _DEFAULT_DAILY_LIMIT
        ),
        approval_threshold=(
            admin_policy.approval_threshold if admin_policy else _DEFAULT_APPROVAL_THRESHOLD
        ),
        allowed_categories=list(admin_policy.allowed_categories) if admin_policy else [],
        blocked_categories=list(admin_policy.blocked_categories) if admin_policy else [],
        require_approval_for_new_merchant=(
            admin_policy.require_approval_for_new_merchant if admin_policy else False
        ),
    )


@router.post("/register")
async def register(
    req: RegisterRequest,
    response: Response,
    db: AsyncSession = Depends(get_db),
    config: AppConfig = Depends(get_app_config),
    shopify: ShopifyPort = Depends(get_shopify_port),
):
    email = req.email.strip().lower()
    if await get_user_by_email(db, email) is not None:
        raise ValidationError("an account with that email already exists", email=email)

    # First account to exist becomes the admin; everyone after shops.
    existing_users = await db.scalar(select(func.count()).select_from(User)) or 0
    role = UserRole.ADMIN if existing_users == 0 else UserRole.CUSTOMER

    user = await create_user(
        db, email=email, display_name=req.display_name, password_hash=hash_password(req.password)
    )
    user.role = role
    await db.flush()

    if role == UserRole.CUSTOMER:
        await _seed_customer_policy(db, user)

        # Mirror the shopper into Shopify. Best-effort by design: this needs the
        # `write_customers` scope plus protected-customer-data approval, and a
        # store missing either will refuse. A local customer must remain fully
        # usable regardless, so a refusal is logged and registration proceeds
        # (same posture as razorpay/factory.py's NullRazorpayClient).
        try:
            shopify_customer_id = await shopify.create_customer(
                email=user.email, display_name=user.display_name
            )
            if shopify_customer_id:
                user.shopify_customer_id = shopify_customer_id
                await db.flush()
        except AgentCommerceError as exc:
            logger.warning(
                "Shopify customer record not created for %s: %s", user.email, exc.message
            )

    _set_cookie(response, user.id, config)
    return _user_payload(user)


@router.post("/login")
async def login(
    req: LoginRequest,
    response: Response,
    db: AsyncSession = Depends(get_db),
    config: AppConfig = Depends(get_app_config),
):
    """One login form for both roles: the role comes from the stored account."""
    user = await get_user_by_email(db, req.email.strip().lower())
    if user is None:
        # Same message/shape as a wrong password: never reveal whether an email exists.
        raise AuthorizationError("invalid email or password")
    require_password_match(req.password, user.password_hash)
    _set_cookie(response, user.id, config)
    return _user_payload(user)


@router.post("/logout")
async def logout(response: Response):
    response.delete_cookie(SESSION_COOKIE_NAME)
    return {"status": "logged_out"}


@router.get("/me")
async def me(user: User = Depends(current_user)):
    return _user_payload(user)
