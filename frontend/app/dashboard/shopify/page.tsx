"use client";

import { FormEvent, useEffect, useState } from "react";
import { useMerchant } from "@/lib/merchant-context";
import { api, ApiError } from "@/lib/api";
import { ErrorBanner, SuccessBanner } from "@/components/ErrorBanner";
import { SyncStatusPanel } from "@/components/SyncStatusPanel";
import { SHOPIFY_SCOPES } from "@/lib/shopify-scopes";
import { ShopifySyncResult, ShopifySyncStatus } from "@/lib/types";

export default function ShopifyConnectionPage() {
  const { selected, refresh: refreshMerchants } = useMerchant();
  const [status, setStatus] = useState<ShopifySyncStatus | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [success, setSuccess] = useState<string | null>(null);
  const [submitting, setSubmitting] = useState(false);

  const [shopDomain, setShopDomain] = useState("");
  const [accessToken, setAccessToken] = useState("");

  async function loadStatus() {
    if (!selected) return;
    try {
      const s = await api.get<ShopifySyncStatus>(
        `/api/merchants/${selected.id}/shopify/status`
      );
      setStatus(s);
    } catch (err) {
      setError(err instanceof ApiError ? err.message : "Failed to load status");
    }
  }

  useEffect(() => {
    loadStatus();
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [selected?.id]);

  async function onConnect(e: FormEvent) {
    e.preventDefault();
    if (!selected) return;
    setSubmitting(true);
    setError(null);
    setSuccess(null);
    try {
      await api.post(`/api/merchants/${selected.id}/shopify/connect`, {
        shop_domain: shopDomain,
        access_token: accessToken,
      });
      setSuccess("Shopify connected.");
      await refreshMerchants();
      await loadStatus();
    } catch (err) {
      setError(err instanceof ApiError ? err.message : "Failed to connect Shopify");
    } finally {
      setSubmitting(false);
    }
  }

  async function onSync() {
    if (!selected) return;
    setSubmitting(true);
    setError(null);
    setSuccess(null);
    try {
      const result = await api.post<ShopifySyncResult>(
        `/api/merchants/${selected.id}/shopify/sync`
      );
      setSuccess(
        `Synced ${result.products_synced} products, ${result.variants_synced} variants.`
      );
      await loadStatus();
    } catch (err) {
      setError(err instanceof ApiError ? err.message : "Sync failed");
    } finally {
      setSubmitting(false);
    }
  }

  if (!selected) {
    return <p className="text-sm text-zinc-500">Select a merchant first.</p>;
  }

  return (
    <div className="max-w-3xl space-y-6">
      <div>
        <h1 className="text-2xl font-semibold text-zinc-900 dark:text-zinc-50">
          Shopify connection
        </h1>
        <p className="mt-1 text-sm text-zinc-500">{selected.name}</p>
      </div>

      <ErrorBanner message={error} />
      <SuccessBanner message={success} />

      <SyncStatusPanel status={status} connected={selected.shopify.connected} />

      <div className="card space-y-4">
        <div className="flex items-center justify-between">
          <h2 className="text-lg font-medium">
            {selected.shopify.connected ? "Reconnect / update credentials" : "Connect Shopify"}
          </h2>
          {selected.shopify.connected && (
            <button className="btn-secondary" onClick={onSync} disabled={submitting}>
              {submitting ? "Syncing..." : "Re-run sync"}
            </button>
          )}
        </div>
        <form onSubmit={onConnect} className="space-y-4">
          <div>
            <label className="field-label" htmlFor="shopDomain">
              Shop domain
            </label>
            <input
              id="shopDomain"
              required
              className="field-input"
              value={shopDomain}
              onChange={(e) => setShopDomain(e.target.value)}
              placeholder={selected.shopify.shop_domain ?? "your-store.myshopify.com"}
            />
          </div>
          <div>
            <label className="field-label" htmlFor="accessToken">
              Admin API access token
            </label>
            <input
              id="accessToken"
              required
              type="password"
              className="field-input"
              value={accessToken}
              onChange={(e) => setAccessToken(e.target.value)}
              placeholder="shpat_..."
            />
          </div>
          <button type="submit" disabled={submitting} className="btn-primary">
            {submitting ? "Connecting..." : "Save connection"}
          </button>
        </form>
      </div>

      <div className="card">
        <h2 className="text-lg font-medium">Requested scopes</h2>
        <ul className="mt-3 space-y-2">
          {SHOPIFY_SCOPES.map((s) => (
            <li key={s.scope} className="text-sm">
              <span className="font-mono text-zinc-900 dark:text-zinc-100">{s.scope}</span>
              <span className="text-zinc-500"> — {s.description}</span>
            </li>
          ))}
        </ul>
      </div>
    </div>
  );
}
