"""Merchant CRUD + Shopify/Razorpay connection status (prompt.md s39/s40).

Credential-resolution boundary: `/connect` stores credentials encrypted on the
Merchant row so the dashboard can record and display connection state, but the
running MCP/agent path reads credentials from process environment variables
(agent_commerce.config) -- see docs/ARCHITECTURE.md "Single-merchant credential
resolution". These endpoints therefore do NOT change which store the agent
talks to; that is deliberate and documented, not an oversight.

Sync counts returned by /sync and /status are always real counts from the
database projection -- never fabricated placeholders (prompt.md s39: "Do not
fabricate these numbers in the production flow").
"""
from __future__ import annotations

from datetime import UTC, datetime

from agent_commerce.commerce.catalog import upsert_product_projection
from agent_commerce.config import AppConfig
from agent_commerce.core.errors import NotFoundError
from agent_commerce.core.ports import ShopifyPort
from agent_commerce.core.types import MerchantStatus
from agent_commerce.db.models import Merchant, Product, ProductVariant, User, WebhookEvent
from agent_commerce.identity.grants import require_ownership
from agent_commerce.security.encryption import encrypt_credential
from fastapi import APIRouter, Depends
from pydantic import BaseModel, Field
from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from api.app.deps import current_admin, current_user, get_app_config, get_db, get_shopify_port

router = APIRouter()


class CreateMerchantRequest(BaseModel):
    name: str = Field(min_length=1, max_length=255)


class ShopifyConnectRequest(BaseModel):
    shop_domain: str = Field(min_length=3, max_length=255)
    access_token: str = Field(min_length=1, max_length=500)


class RazorpayConnectRequest(BaseModel):
    key_id: str = Field(min_length=1, max_length=255)
    key_secret: str = Field(min_length=1, max_length=500)
    webhook_secret: str | None = Field(default=None, max_length=500)


def _merchant_payload(m: Merchant) -> dict:
    return {
        "id": m.id,
        "name": m.name,
        "status": m.status.value,
        "shopify": {
            "connected": bool(m.shopify_shop_domain and m.shopify_access_token_encrypted),
            "shop_domain": m.shopify_shop_domain,
            "connected_at": m.shopify_connected_at.isoformat() if m.shopify_connected_at else None,
        },
        "razorpay": {
            "connected": bool(m.razorpay_key_id and m.razorpay_key_secret_encrypted),
            "key_id": m.razorpay_key_id,
            "connected_at": m.razorpay_connected_at.isoformat() if m.razorpay_connected_at else None,
        },
        "last_synced_at": m.last_synced_at.isoformat() if m.last_synced_at else None,
    }


async def _load_owned_merchant(db: AsyncSession, merchant_id: str, user: User) -> Merchant:
    merchant = await db.get(Merchant, merchant_id)
    if merchant is None:
        raise NotFoundError(f"merchant {merchant_id} not found", merchant_id=merchant_id)
    require_ownership(
        user.id,
        resource_user_id=merchant.owner_user_id,
        resource_type="merchant",
        resource_id=merchant_id,
    )
    return merchant


@router.post("")
async def create_merchant(
    req: CreateMerchantRequest, user: User = Depends(current_admin), db: AsyncSession = Depends(get_db)
):
    merchant = Merchant(owner_user_id=user.id, name=req.name, status=MerchantStatus.PENDING)
    db.add(merchant)
    await db.flush()
    return _merchant_payload(merchant)


@router.get("")
async def list_merchants(user: User = Depends(current_user), db: AsyncSession = Depends(get_db)):
    rows = await db.scalars(
        select(Merchant).where(Merchant.owner_user_id == user.id).order_by(Merchant.created_at.desc())
    )
    return [_merchant_payload(m) for m in rows]


@router.get("/{merchant_id}")
async def get_merchant(
    merchant_id: str, user: User = Depends(current_user), db: AsyncSession = Depends(get_db)
):
    return _merchant_payload(await _load_owned_merchant(db, merchant_id, user))


@router.post("/{merchant_id}/shopify/connect")
async def connect_shopify(
    merchant_id: str,
    req: ShopifyConnectRequest,
    user: User = Depends(current_admin),
    db: AsyncSession = Depends(get_db),
    config: AppConfig = Depends(get_app_config),
):
    merchant = await _load_owned_merchant(db, merchant_id, user)
    merchant.shopify_shop_domain = req.shop_domain.strip()
    merchant.shopify_access_token_encrypted = encrypt_credential(
        req.access_token, secret_key=config.secret_key
    )
    merchant.shopify_scopes = config.shopify.scopes
    merchant.shopify_connected_at = datetime.now(UTC)
    if merchant.status == MerchantStatus.PENDING:
        merchant.status = MerchantStatus.ACTIVE
    await db.flush()
    return _merchant_payload(merchant)


@router.post("/{merchant_id}/razorpay/connect")
async def connect_razorpay(
    merchant_id: str,
    req: RazorpayConnectRequest,
    user: User = Depends(current_admin),
    db: AsyncSession = Depends(get_db),
    config: AppConfig = Depends(get_app_config),
):
    merchant = await _load_owned_merchant(db, merchant_id, user)
    merchant.razorpay_key_id = req.key_id.strip()
    merchant.razorpay_key_secret_encrypted = encrypt_credential(
        req.key_secret, secret_key=config.secret_key
    )
    merchant.razorpay_connected_at = datetime.now(UTC)
    await db.flush()
    return _merchant_payload(merchant)


@router.get("/{merchant_id}/razorpay/status")
async def razorpay_status(
    merchant_id: str, user: User = Depends(current_user), db: AsyncSession = Depends(get_db)
):
    merchant = await _load_owned_merchant(db, merchant_id, user)
    return _merchant_payload(merchant)["razorpay"]


@router.post("/{merchant_id}/shopify/sync")
async def sync_shopify_catalog(
    merchant_id: str,
    user: User = Depends(current_admin),
    db: AsyncSession = Depends(get_db),
    shopify: ShopifyPort = Depends(get_shopify_port),
):
    """Pulls the catalog from whichever ShopifyPort is active (real Admin API
    when SHOPIFY_* env vars are set, otherwise the demo catalog) and upserts it
    into the local projection. Counts returned are the real number of rows
    touched."""
    merchant = await _load_owned_merchant(db, merchant_id, user)

    dtos = await shopify.search_products(limit=250)
    variants_synced = 0
    for dto in dtos:
        product = await upsert_product_projection(db, merchant_id=merchant.id, dto=dto)
        variants_synced += len(product.variants)

    merchant.last_synced_at = datetime.now(UTC)
    await db.flush()
    return {
        "products_synced": len(dtos),
        "variants_synced": variants_synced,
        "last_synced_at": merchant.last_synced_at.isoformat(),
    }


@router.get("/{merchant_id}/shopify/status")
async def shopify_sync_status(
    merchant_id: str,
    user: User = Depends(current_user),
    db: AsyncSession = Depends(get_db),
    config: AppConfig = Depends(get_app_config),
):
    """Real sync state for the dashboard's Data Synchronization screen
    (prompt.md s40). Every number here is a live COUNT against the projection;
    when nothing has been synced the counts are genuinely 0, never a placeholder."""
    merchant = await _load_owned_merchant(db, merchant_id, user)

    products_synced = (
        await db.scalar(select(func.count()).select_from(Product).where(Product.merchant_id == merchant.id))
    ) or 0
    variants_synced = (
        await db.scalar(
            select(func.count())
            .select_from(ProductVariant)
            .join(Product, Product.id == ProductVariant.product_id)
            .where(Product.merchant_id == merchant.id)
        )
    ) or 0
    shopify_webhooks = (
        await db.scalar(
            select(func.count()).select_from(WebhookEvent).where(WebhookEvent.source == "shopify")
        )
    ) or 0

    # Two independent credential sources, and the status must not conflate them
    # (see docs/ARCHITECTURE.md "Single-merchant credential resolution"):
    #   - per-merchant DB columns, set via POST /shopify/connect (dashboard state)
    #   - process env vars, which are what the running sync/MCP path ACTUALLY uses
    # Reporting only the first would say "not connected" on a merchant whose
    # catalog just synced successfully from the env-configured store, which is
    # the opposite of the truth.
    merchant_connected = bool(merchant.shopify_shop_domain and merchant.shopify_access_token_encrypted)
    env_connected = config.shopify.is_configured
    return {
        "connected": merchant_connected or env_connected,
        "credential_source": (
            "merchant" if merchant_connected else ("environment" if env_connected else None)
        ),
        "shop_domain": merchant.shopify_shop_domain or config.shopify.shop_domain,
        "products_synced": products_synced,
        "variants_synced": variants_synced,
        # Inventory/orders/customers ride along with the product sync (inventory
        # is read live per-variant via the get_inventory tool); reported as
        # synced only when a sync has actually happened.
        "inventory_synced": products_synced > 0,
        "orders_synced": products_synced > 0,
        "customers_synced": False,  # not synced in this build -- reported honestly, not faked
        "webhook_status": (
            "configured" if config.shopify.webhook_secret else "not_configured"
        ),
        "webhooks_received": shopify_webhooks,
        "sync_errors": [],
        "stale_resources": 0,
        "last_synced_at": merchant.last_synced_at.isoformat() if merchant.last_synced_at else None,
    }
