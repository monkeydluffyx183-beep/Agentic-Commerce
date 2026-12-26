"use client";

import { FormEvent, useEffect, useState } from "react";
import { useRouter } from "next/navigation";
import { RequireAuth } from "@/components/RequireAuth";
import { OnboardingSteps } from "@/components/OnboardingSteps";
import { SyncStatusPanel } from "@/components/SyncStatusPanel";
import { ErrorBanner, SuccessBanner } from "@/components/ErrorBanner";
import { api, ApiError } from "@/lib/api";
import { MCP_ENDPOINT_URL } from "@/lib/config";
import { SHOPIFY_SCOPES } from "@/lib/shopify-scopes";
import {
  Merchant,
  Policy,
  ShopifySyncResult,
  ShopifySyncStatus,
} from "@/lib/types";

const CATEGORY_OPTIONS = ["electronics", "clothing", "books", "home", "beauty", "sports"];

function OnboardingFlow() {
  const router = useRouter();
  const [step, setStep] = useState(1);
  const [error, setError] = useState<string | null>(null);
  const [submitting, setSubmitting] = useState(false);

  const [merchant, setMerchant] = useState<Merchant | null>(null);

  // Step 1 fields
  const [merchantName, setMerchantName] = useState("");
  const [shopDomain, setShopDomain] = useState("");
  const [accessToken, setAccessToken] = useState("");

  // Step 3 sync
  const [syncStatus, setSyncStatus] = useState<ShopifySyncStatus | null>(null);
  const [syncResult, setSyncResult] = useState<ShopifySyncResult | null>(null);

  // Step 4 Razorpay
  const [keyId, setKeyId] = useState("");
  const [keySecret, setKeySecret] = useState("");
  const [webhookSecret, setWebhookSecret] = useState("");

  // Step 5 policy
  const [maxTransactionAmount, setMaxTransactionAmount] = useState("5000");
  const [dailySpendLimit, setDailySpendLimit] = useState("15000");
  const [approvalThreshold, setApprovalThreshold] = useState("2000");
  const [allowedCategories, setAllowedCategories] = useState<string[]>([
    "electronics",
    "clothing",
    "books",
  ]);
  const [blockedCategories, setBlockedCategories] = useState<string[]>([]);
  const [requireApprovalForNewMerchant, setRequireApprovalForNewMerchant] =
    useState(false);

  async function onConnectShopify(e: FormEvent) {
    e.preventDefault();
    setSubmitting(true);
    setError(null);
    try {
      let m = merchant;
      if (!m) {
        m = await api.post<Merchant>("/api/merchants", { name: merchantName });
        setMerchant(m);
      }
      await api.post(`/api/merchants/${m.id}/shopify/connect`, {
        shop_domain: shopDomain,
        access_token: accessToken,
      });
      const refreshed = await api.get<Merchant>(`/api/merchants/${m.id}`);
      setMerchant(refreshed);
      setStep(2);
    } catch (err) {
      setError(err instanceof ApiError ? err.message : "Failed to connect Shopify");
    } finally {
      setSubmitting(false);
    }
  }

  async function refreshSyncStatus() {
    if (!merchant) return;
    try {
      const status = await api.get<ShopifySyncStatus>(
        `/api/merchants/${merchant.id}/shopify/status`
      );
      setSyncStatus(status);
    } catch (err) {
      setError(err instanceof ApiError ? err.message : "Failed to load sync status");
    }
  }

  useEffect(() => {
    if (step === 3 && merchant) {
      refreshSyncStatus();
    }
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [step, merchant?.id]);

  async function onManualSync() {
    if (!merchant) return;
    setSubmitting(true);
    setError(null);
    try {
      const result = await api.post<ShopifySyncResult>(
        `/api/merchants/${merchant.id}/shopify/sync`
      );
      setSyncResult(result);
      await refreshSyncStatus();
    } catch (err) {
      setError(err instanceof ApiError ? err.message : "Sync failed");
    } finally {
      setSubmitting(false);
    }
  }

  async function onConnectRazorpay(e: FormEvent) {
    e.preventDefault();
    if (!merchant) return;
    setSubmitting(true);
    setError(null);
    try {
      await api.post(`/api/merchants/${merchant.id}/razorpay/connect`, {
        key_id: keyId,
        key_secret: keySecret,
        webhook_secret: webhookSecret,
      });
      const refreshed = await api.get<Merchant>(`/api/merchants/${merchant.id}`);
      setMerchant(refreshed);
      setStep(5);
    } catch (err) {
      setError(err instanceof ApiError ? err.message : "Failed to connect Razorpay");
    } finally {
      setSubmitting(false);
    }
  }

  async function onSavePolicy(e: FormEvent) {
    e.preventDefault();
    setSubmitting(true);
    setError(null);
    const body = {
      max_transaction_amount: Number(maxTransactionAmount),
      daily_spend_limit: Number(dailySpendLimit),
      approval_threshold: Number(approvalThreshold),
      allowed_categories: allowedCategories,
      blocked_categories: blockedCategories,
      require_approval_for_new_merchant: requireApprovalForNewMerchant,
    };
    try {
      try {
        await api.post<Policy>("/api/policies", body);
      } catch (err) {
        // 400 means one already exists -- fall back to PUT (new version).
        if (err instanceof ApiError && err.status === 400) {
          await api.put<Policy>("/api/policies", body);
        } else {
          throw err;
        }
      }
      setStep(6);
    } catch (err) {
      setError(err instanceof ApiError ? err.message : "Failed to save policy");
    } finally {
      setSubmitting(false);
    }
  }

  function toggleCategory(
    list: string[],
    setList: (v: string[]) => void,
    category: string
  ) {
    if (list.includes(category)) {
      setList(list.filter((c) => c !== category));
    } else {
      setList([...list, category]);
    }
  }

  return (
    <div className="mx-auto max-w-3xl space-y-6 p-8">
      <div>
        <h1 className="text-2xl font-semibold text-zinc-900 dark:text-zinc-50">
          Onboard a merchant
        </h1>
        <p className="mt-1 text-sm text-zinc-500">
          Connect Shopify and Razorpay, then configure the agent policy.
        </p>
      </div>

      <OnboardingSteps current={step} />

      <ErrorBanner message={error} />

      {step === 1 && (
        <form onSubmit={onConnectShopify} className="card space-y-4">
          <h2 className="text-lg font-medium">Step 1 — Connect Shopify</h2>
          {!merchant && (
            <div>
              <label className="field-label" htmlFor="merchantName">
                Merchant name
              </label>
              <input
                id="merchantName"
                required
                className="field-input"
                value={merchantName}
                onChange={(e) => setMerchantName(e.target.value)}
                placeholder="Example Store"
              />
            </div>
          )}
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
              placeholder="your-store.myshopify.com"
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
            <p className="field-hint">
              From your dev store&apos;s Admin → Settings → Apps and sales
              channels → Develop apps. Never shared or logged in plaintext.
            </p>
          </div>
          <button type="submit" disabled={submitting} className="btn-primary">
            {submitting ? "Connecting..." : "Connect Shopify"}
          </button>
        </form>
      )}

      {step === 2 && (
        <div className="card space-y-4">
          <h2 className="text-lg font-medium">Step 2 — Approve scopes</h2>
          <p className="text-sm text-zinc-600 dark:text-zinc-400">
            The agent runtime will request the following Shopify Admin API
            scopes (configured via <code>SHOPIFY_SCOPES</code>):
          </p>
          <ul className="space-y-2">
            {SHOPIFY_SCOPES.map((s) => (
              <li
                key={s.scope}
                className="flex items-start justify-between gap-4 rounded-md border border-zinc-200 p-3 dark:border-zinc-800"
              >
                <div>
                  <p className="font-mono text-sm text-zinc-900 dark:text-zinc-100">
                    {s.scope}
                  </p>
                  <p className="text-xs text-zinc-500">{s.description}</p>
                </div>
              </li>
            ))}
          </ul>
          <button className="btn-primary" onClick={() => setStep(3)}>
            Approve and continue
          </button>
        </div>
      )}

      {step === 3 && (
        <div className="card space-y-4">
          <h2 className="text-lg font-medium">Step 3 — Initial synchronization</h2>
          <SyncStatusPanel status={syncStatus} connected={!!merchant?.shopify.connected} />
          {syncResult && (
            <SuccessBanner
              message={`Synced ${syncResult.products_synced} products, ${syncResult.variants_synced} variants.`}
            />
          )}
          <div className="flex gap-3">
            <button className="btn-secondary" onClick={onManualSync} disabled={submitting}>
              {submitting ? "Syncing..." : "Re-run sync"}
            </button>
            <button className="btn-secondary" onClick={refreshSyncStatus}>
              Refresh status
            </button>
            <button className="btn-primary" onClick={() => setStep(4)}>
              Continue
            </button>
          </div>
        </div>
      )}

      {step === 4 && (
        <form onSubmit={onConnectRazorpay} className="card space-y-4">
          <h2 className="text-lg font-medium">Step 4 — Connect Razorpay</h2>
          <div>
            <label className="field-label" htmlFor="keyId">
              Key ID
            </label>
            <input
              id="keyId"
              required
              className="field-input"
              value={keyId}
              onChange={(e) => setKeyId(e.target.value)}
              placeholder="rzp_test_..."
            />
          </div>
          <div>
            <label className="field-label" htmlFor="keySecret">
              Key secret
            </label>
            <input
              id="keySecret"
              required
              type="password"
              className="field-input"
              value={keySecret}
              onChange={(e) => setKeySecret(e.target.value)}
            />
          </div>
          <div>
            <label className="field-label" htmlFor="webhookSecret">
              Webhook secret
            </label>
            <input
              id="webhookSecret"
              required
              type="password"
              className="field-input"
              value={webhookSecret}
              onChange={(e) => setWebhookSecret(e.target.value)}
            />
          </div>
          <p className="field-hint">Test Mode credentials only.</p>
          <button type="submit" disabled={submitting} className="btn-primary">
            {submitting ? "Connecting..." : "Connect Razorpay"}
          </button>
        </form>
      )}

      {step === 5 && (
        <form onSubmit={onSavePolicy} className="card space-y-4">
          <h2 className="text-lg font-medium">Step 5 — Configure agent policy</h2>
          <div className="grid grid-cols-1 gap-4 sm:grid-cols-3">
            <div>
              <label className="field-label" htmlFor="maxTx">
                Max transaction amount
              </label>
              <input
                id="maxTx"
                type="number"
                min={0}
                required
                className="field-input"
                value={maxTransactionAmount}
                onChange={(e) => setMaxTransactionAmount(e.target.value)}
              />
            </div>
            <div>
              <label className="field-label" htmlFor="dailyLimit">
                Daily spend limit
              </label>
              <input
                id="dailyLimit"
                type="number"
                min={0}
                required
                className="field-input"
                value={dailySpendLimit}
                onChange={(e) => setDailySpendLimit(e.target.value)}
              />
            </div>
            <div>
              <label className="field-label" htmlFor="approvalThreshold">
                Approval threshold
              </label>
              <input
                id="approvalThreshold"
                type="number"
                min={0}
                required
                className="field-input"
                value={approvalThreshold}
                onChange={(e) => setApprovalThreshold(e.target.value)}
              />
            </div>
          </div>

          <div>
            <p className="field-label">Allowed categories</p>
            <div className="flex flex-wrap gap-2">
              {CATEGORY_OPTIONS.map((cat) => (
                <label
                  key={cat}
                  className="flex items-center gap-2 rounded-md border border-zinc-300 px-3 py-1.5 text-sm dark:border-zinc-700"
                >
                  <input
                    type="checkbox"
                    checked={allowedCategories.includes(cat)}
                    onChange={() =>
                      toggleCategory(allowedCategories, setAllowedCategories, cat)
                    }
                  />
                  {cat}
                </label>
              ))}
            </div>
          </div>

          <div>
            <p className="field-label">Blocked categories</p>
            <div className="flex flex-wrap gap-2">
              {CATEGORY_OPTIONS.map((cat) => (
                <label
                  key={cat}
                  className="flex items-center gap-2 rounded-md border border-zinc-300 px-3 py-1.5 text-sm dark:border-zinc-700"
                >
                  <input
                    type="checkbox"
                    checked={blockedCategories.includes(cat)}
                    onChange={() =>
                      toggleCategory(blockedCategories, setBlockedCategories, cat)
                    }
                  />
                  {cat}
                </label>
              ))}
            </div>
          </div>

          <label className="flex items-center gap-2 text-sm">
            <input
              type="checkbox"
              checked={requireApprovalForNewMerchant}
              onChange={(e) => setRequireApprovalForNewMerchant(e.target.checked)}
            />
            Require approval for purchases from a new merchant
          </label>

          <button type="submit" disabled={submitting} className="btn-primary">
            {submitting ? "Saving..." : "Save policy"}
          </button>
        </form>
      )}

      {step === 6 && (
        <div className="card space-y-4">
          <h2 className="text-lg font-medium">Step 6 — Enable MCP</h2>
          <p className="text-sm text-zinc-600 dark:text-zinc-400">
            MCP is always mounted — no separate &quot;enable&quot; action is
            needed. Your unified MCP server is live at:
          </p>
          <code className="block rounded-md bg-zinc-100 p-3 text-sm dark:bg-zinc-800">
            {MCP_ENDPOINT_URL}
          </code>
          <div className="flex items-center gap-2 text-sm text-green-700 dark:text-green-400">
            <span>✓</span>
            <span>MCP Active</span>
          </div>
          <button className="btn-primary" onClick={() => router.push("/dashboard")}>
            Go to dashboard
          </button>
        </div>
      )}
    </div>
  );
}

export default function OnboardingPage() {
  return (
    <RequireAuth>
      <OnboardingFlow />
    </RequireAuth>
  );
}
