"""Cart operations. Purely local control-plane state: a cart holds quantities
against variants already known to our Product/Variant projection (itself kept
current from live Shopify Admin API calls in commerce/catalog.py). No Shopify
call happens here.

Why not mirror to a Shopify Storefront cart: our payment flow goes through
Razorpay, never Shopify's native checkout, so a live Storefront cart's
checkout_url would be dead functionality. Shopify only needs to become
authoritative at the moment we commit to a purchase -- which is exactly what
commerce/checkout.py does by building a real Shopify Draft Order from this
cart's contents. Keeping the cart local avoids a second Shopify credential
(Storefront API token) for a boundary that adds no functional value; see
docs/ARCHITECTURE.md "Shopify integration boundary" for the full rationale.

Every function requires a RequestContext and enforces ownership + scope before
touching a Cart row (prompt.md s16/s17).
"""
from __future__ import annotations

from sqlalchemy.ext.asyncio import AsyncSession

from agent_commerce.core.errors import NotFoundError, ValidationError
from agent_commerce.core.types import RequestContext, Scope
from agent_commerce.db.models import Cart, CartItem, ProductVariant
from agent_commerce.identity.grants import require_ownership, require_scope


async def _load_owned_cart(session: AsyncSession, ctx: RequestContext, cart_id: str) -> Cart:
    cart = await session.get(Cart, cart_id)
    if cart is None:
        raise NotFoundError(f"cart {cart_id} not found", cart_id=cart_id)
    require_ownership(ctx.user_id, resource_user_id=cart.user_id, resource_type="cart", resource_id=cart_id)
    return cart


async def _resolve_variant(session: AsyncSession, variant_id: str) -> ProductVariant:
    variant = await session.get(ProductVariant, variant_id)
    if variant is None:
        raise NotFoundError(f"variant {variant_id} not found", variant_id=variant_id)
    return variant


async def create_cart(session: AsyncSession, ctx: RequestContext, *, lines: list[dict]) -> Cart:
    require_scope(ctx, Scope.CART_WRITE)
    if not lines:
        raise ValidationError("create_cart requires at least one line item")

    resolved: list[tuple[ProductVariant, int]] = []
    for line in lines:
        variant = await _resolve_variant(session, line["variant_id"])
        qty = int(line["quantity"])
        if qty <= 0:
            raise ValidationError("quantity must be positive", variant_id=variant.id)
        resolved.append((variant, qty))

    cart = Cart(merchant_id=ctx.merchant_id, user_id=ctx.user_id, agent_id=ctx.agent_id, status="active")
    session.add(cart)
    await session.flush()
    for variant, qty in resolved:
        session.add(CartItem(cart_id=cart.id, variant_id=variant.id, quantity=qty))
    await session.flush()
    # CartItems above were added via raw FK (session.add), not through
    # cart.items.append(...), so the in-memory collection is stale relative to
    # what flush() just persisted. An explicit refresh (an awaited query) is
    # required here -- SQLAlchemy's async ORM raises MissingGreenlet on an
    # unawaited implicit lazy load, and that's exactly what a bare `cart.items`
    # access would trigger for a cascade="all, delete-orphan" collection whose
    # membership flush() needs to reconcile.
    await session.refresh(cart, attribute_names=["items"])
    return cart


async def add_to_cart(session: AsyncSession, ctx: RequestContext, *, cart_id: str, lines: list[dict]) -> Cart:
    require_scope(ctx, Scope.CART_WRITE)
    cart = await _load_owned_cart(session, ctx, cart_id)

    resolved: list[tuple[ProductVariant, int]] = []
    for line in lines:
        variant = await _resolve_variant(session, line["variant_id"])
        qty = int(line["quantity"])
        if qty <= 0:
            raise ValidationError("quantity must be positive", variant_id=variant.id)
        resolved.append((variant, qty))

    existing = {item.variant_id: item for item in cart.items}
    for variant, qty in resolved:
        if variant.id in existing:
            existing[variant.id].quantity += qty
        else:
            session.add(CartItem(cart_id=cart.id, variant_id=variant.id, quantity=qty))
    await session.flush()
    await session.refresh(cart, attribute_names=["items"])
    return cart


async def remove_from_cart(session: AsyncSession, ctx: RequestContext, *, cart_id: str, variant_ids: list[str]) -> Cart:
    require_scope(ctx, Scope.CART_WRITE)
    cart = await _load_owned_cart(session, ctx, cart_id)

    to_remove = [item for item in cart.items if item.variant_id in set(variant_ids)]
    for item in to_remove:
        await session.delete(item)
    await session.flush()
    await session.refresh(cart, attribute_names=["items"])
    return cart


async def update_cart(session: AsyncSession, ctx: RequestContext, *, cart_id: str, lines: list[dict]) -> Cart:
    """lines: [{"variant_id": ..., "quantity": ...}] -- sets absolute quantity."""
    require_scope(ctx, Scope.CART_WRITE)
    cart = await _load_owned_cart(session, ctx, cart_id)

    by_variant = {item.variant_id: item for item in cart.items}
    for line in lines:
        variant_id = line["variant_id"]
        qty = int(line["quantity"])
        if qty < 0:
            raise ValidationError("quantity cannot be negative", variant_id=variant_id)
        item = by_variant.get(variant_id)
        if item is None:
            raise NotFoundError(f"variant {variant_id} not in cart {cart_id}", variant_id=variant_id)
        if qty == 0:
            await session.delete(item)
        else:
            item.quantity = qty
    await session.flush()
    await session.refresh(cart, attribute_names=["items"])
    return cart


async def get_cart(session: AsyncSession, ctx: RequestContext, *, cart_id: str) -> Cart:
    require_scope(ctx, Scope.CART_READ)
    return await _load_owned_cart(session, ctx, cart_id)


async def get_active_cart(session: AsyncSession, ctx: RequestContext) -> Cart | None:
    """The caller's most recent active cart, or None if they have none.

    Why this exists: an agent connecting fresh (a new Claude/ChatGPT
    conversation, or any client that lost its transcript) has no cart_id in
    context and no way to discover one -- get_cart requires an id it cannot
    obtain. Observed failure: the model invented a plausible-looking
    `"user_cart_id"`, got not_found, and every subsequent cart read failed,
    so the cart looked permanently empty. Scoped to ctx.user_id, so this can
    only ever surface the caller's own cart.
    """
    from sqlalchemy import select

    cart = await session.scalar(
        select(Cart)
        .where(Cart.user_id == ctx.user_id, Cart.status == "active")
        .order_by(Cart.created_at.desc())
        .limit(1)
    )
    if cart is not None:
        await session.refresh(cart, attribute_names=["items"])
    return cart
