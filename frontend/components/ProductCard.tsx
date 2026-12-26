"use client";

import { useState } from "react";

/**
 * A product surfaced by a real `search_catalog` tool result.
 *
 * Everything shown comes from the tool output: title, vendor, the Shopify CDN
 * image, the variant's real price and currency, and live inventory. Nothing is
 * synthesized here — if a field is absent the card omits it rather than
 * inventing a placeholder value.
 *
 * The action buttons don't ask the LLM to act; they call the tool directly
 * (see api/app/routes/chat.py:run_action). Same choke point, same policy and
 * approval gates — a button can't buy something the agent would have needed
 * approval for.
 */

export interface ProductVariantData {
  variant_id: string;
  title?: string;
  price: string;
  currency?: string;
  available?: boolean;
  inventory_quantity?: number;
}

export interface ProductData {
  product_id: string;
  title: string;
  description?: string | null;
  vendor?: string | null;
  category?: string | null;
  image_url?: string | null;
  image_alt?: string | null;
  online_store_url?: string | null;
  variants?: ProductVariantData[];
}

export function formatPrice(amount?: string | number | null, currency?: string | null): string {
  if (amount === null || amount === undefined || amount === "") return "—";
  const value = typeof amount === "string" ? Number(amount) : amount;
  if (Number.isNaN(value)) return String(amount);
  if (!currency) return value.toLocaleString();
  try {
    // Real currency formatting: the store may be USD, INR, or anything else —
    // never hardcode a symbol (see the currency bug fixed in shopify/adapters.py).
    return new Intl.NumberFormat(undefined, {
      style: "currency",
      currency,
      maximumFractionDigits: 2,
    }).format(value);
  } catch {
    return `${value.toLocaleString()} ${currency}`;
  }
}

export function ProductCard({
  product,
  onAddToCart,
  onBuyNow,
  onViewDetails,
  busy,
  compact = false,
}: {
  product: ProductData;
  onAddToCart?: (variantId: string) => void;
  onBuyNow?: (variantId: string) => void;
  onViewDetails?: (productId: string) => void;
  busy?: boolean;
  /** Rail mode: narrower card, tighter type, secondary links dropped. */
  compact?: boolean;
}) {
  const variants = product.variants ?? [];
  const [variantId, setVariantId] = useState(variants[0]?.variant_id ?? "");
  const variant = variants.find((v) => v.variant_id === variantId) ?? variants[0];

  const soldOut = variant ? variant.available === false : false;
  const lowStock =
    variant?.inventory_quantity !== undefined &&
    variant.inventory_quantity > 0 &&
    variant.inventory_quantity <= 5;

  return (
    <div className="group flex h-full flex-col overflow-hidden rounded-lg border border-zinc-200 bg-white transition-shadow hover:shadow-md dark:border-zinc-800 dark:bg-zinc-900">
      <div className="relative aspect-square overflow-hidden bg-zinc-100 dark:bg-zinc-800">
        {product.image_url ? (
          // eslint-disable-next-line @next/next/no-img-element
          <img
            src={product.image_url}
            alt={product.image_alt || product.title}
            loading="lazy"
            className="h-full w-full object-cover transition-transform duration-300 group-hover:scale-[1.03]"
          />
        ) : (
          <div className="flex h-full w-full items-center justify-center text-[10px] text-zinc-400 dark:text-zinc-500">
            No image
          </div>
        )}

        {soldOut && (
          <div className="absolute inset-0 flex items-center justify-center bg-white/70 dark:bg-zinc-950/70">
            <span className="rounded-full bg-zinc-900 px-2.5 py-1 text-[11px] font-semibold uppercase tracking-wide text-white dark:bg-zinc-100 dark:text-zinc-900">
              Sold out
            </span>
          </div>
        )}
      </div>

      <div className={`flex flex-1 flex-col ${compact ? "gap-1.5 p-2.5" : "gap-2 p-3"}`}>
        <div className="min-w-0">
          {product.vendor && (
            <p className="truncate text-[11px] font-medium uppercase tracking-wide text-zinc-400 dark:text-zinc-500">
              {product.vendor}
            </p>
          )}
          <h3
            className={`font-medium text-zinc-900 dark:text-zinc-100 ${compact ? "line-clamp-2 text-xs leading-snug" : "truncate text-sm"}`}
            title={product.title}
          >
            {product.title}
          </h3>
        </div>

        <div className="flex items-baseline gap-2">
          <span className={`tabular font-semibold text-zinc-900 dark:text-zinc-50 ${compact ? "text-sm" : "text-base"}`}>
            {formatPrice(variant?.price, variant?.currency)}
          </span>
          {lowStock && (
            <span className="text-[11px] font-medium text-amber-600 dark:text-amber-400">
              {variant?.inventory_quantity} left
            </span>
          )}
        </div>

        {variants.length > 1 && (
          <select
            className="w-full rounded-md border border-zinc-300 bg-white px-2 py-1 text-xs dark:border-zinc-700 dark:bg-zinc-950 dark:text-zinc-100"
            value={variantId}
            onChange={(e) => setVariantId(e.target.value)}
            aria-label="Select variant"
          >
            {variants.map((v) => (
              <option key={v.variant_id} value={v.variant_id}>
                {v.title || "Default"} — {formatPrice(v.price, v.currency)}
              </option>
            ))}
          </select>
        )}

        <div className="mt-auto flex flex-col gap-1.5 pt-1">
          <div className="flex gap-1.5">
            {onAddToCart && (
              <button
                onClick={() => variant && onAddToCart(variant.variant_id)}
                disabled={busy || soldOut || !variant}
                className="flex-1 rounded-md border border-zinc-300 bg-white px-2 py-1.5 text-xs font-medium text-zinc-900 transition-colors hover:bg-zinc-50 disabled:cursor-not-allowed disabled:opacity-50 dark:border-zinc-700 dark:bg-zinc-900 dark:text-zinc-100 dark:hover:bg-zinc-800"
              >
                Add to cart
              </button>
            )}
            {onBuyNow && (
              <button
                onClick={() => variant && onBuyNow(variant.variant_id)}
                disabled={busy || soldOut || !variant}
                className="flex-1 rounded-md bg-zinc-900 px-2 py-1.5 text-xs font-medium text-white transition-colors hover:bg-zinc-700 disabled:cursor-not-allowed disabled:opacity-50 dark:bg-zinc-100 dark:text-zinc-900 dark:hover:bg-zinc-300"
              >
                Buy now
              </button>
            )}
          </div>
          {!compact && (
          <div className="flex items-center justify-between gap-2">
            {onViewDetails ? (
              <button
                onClick={() => onViewDetails(product.product_id)}
                className="text-[11px] font-medium text-zinc-500 hover:text-zinc-900 dark:text-zinc-400 dark:hover:text-zinc-100"
              >
                Details
              </button>
            ) : (
              <span />
            )}
            {product.online_store_url && (
              <a
                href={product.online_store_url}
                target="_blank"
                rel="noopener noreferrer"
                className="text-[11px] font-medium text-zinc-500 hover:text-zinc-900 dark:text-zinc-400 dark:hover:text-zinc-100"
              >
                View on store ↗
              </a>
            )}
          </div>
          )}
        </div>
      </div>
    </div>
  );
}

export function ProductRail({
  products,
  onAddToCart,
  onBuyNow,
  onViewDetails,
  busy,
}: {
  products: ProductData[];
  onAddToCart?: (variantId: string) => void;
  onBuyNow?: (variantId: string) => void;
  onViewDetails?: (productId: string) => void;
  busy?: boolean;
}) {
  if (products.length === 0) return null;
  return (
    <div className="chat-rail" role="list" aria-label="Products">
      {products.map((p) => (
        <div key={p.product_id} role="listitem">
          <ProductCard
            product={p}
            onAddToCart={onAddToCart}
            onBuyNow={onBuyNow}
            onViewDetails={onViewDetails}
            busy={busy}
            compact
          />
        </div>
      ))}
    </div>
  );
}
