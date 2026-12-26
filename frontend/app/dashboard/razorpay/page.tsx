"use client";

import { FormEvent, useEffect, useState } from "react";
import { useMerchant } from "@/lib/merchant-context";
import { api, ApiError } from "@/lib/api";
import { ErrorBanner, SuccessBanner } from "@/components/ErrorBanner";
import { StatusBadge } from "@/components/StatusBadge";
import { formatDate } from "@/lib/format";
import { RazorpayConnection } from "@/lib/types";

export default function RazorpayConnectionPage() {
  const { selected, refresh: refreshMerchants } = useMerchant();
  const [status, setStatus] = useState<RazorpayConnection | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [success, setSuccess] = useState<string | null>(null);
  const [submitting, setSubmitting] = useState(false);

  const [keyId, setKeyId] = useState("");
  const [keySecret, setKeySecret] = useState("");
  const [webhookSecret, setWebhookSecret] = useState("");

  async function loadStatus() {
    if (!selected) return;
    try {
      const s = await api.get<RazorpayConnection>(
        `/api/merchants/${selected.id}/razorpay/status`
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
      await api.post(`/api/merchants/${selected.id}/razorpay/connect`, {
        key_id: keyId,
        key_secret: keySecret,
        webhook_secret: webhookSecret,
      });
      setSuccess("Razorpay connected.");
      await refreshMerchants();
      await loadStatus();
    } catch (err) {
      setError(err instanceof ApiError ? err.message : "Failed to connect Razorpay");
    } finally {
      setSubmitting(false);
    }
  }

  if (!selected) {
    return <p className="text-sm text-zinc-500">Select a merchant first.</p>;
  }

  return (
    <div className="max-w-2xl space-y-6">
      <div>
        <h1 className="text-2xl font-semibold text-zinc-900 dark:text-zinc-50">
          Razorpay connection
        </h1>
        <p className="mt-1 text-sm text-zinc-500">{selected.name}</p>
      </div>

      <ErrorBanner message={error} />
      <SuccessBanner message={success} />

      <div className="card">
        <div className="flex items-center justify-between">
          <span className="text-sm text-zinc-500">Status</span>
          <StatusBadge status={status?.connected ? "connected" : "not_connected"} />
        </div>
        <div className="mt-2 flex items-center justify-between">
          <span className="text-sm text-zinc-500">Key ID</span>
          <span className="font-mono text-sm">{status?.key_id ?? "—"}</span>
        </div>
        <div className="mt-2 flex items-center justify-between">
          <span className="text-sm text-zinc-500">Connected at</span>
          <span className="text-sm">{formatDate(status?.connected_at)}</span>
        </div>
      </div>

      <form onSubmit={onConnect} className="card space-y-4">
        <h2 className="text-lg font-medium">
          {status?.connected ? "Update credentials" : "Connect Razorpay"}
        </h2>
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
        <p className="field-hint">Test Mode credentials only. Never production keys.</p>
        <button type="submit" disabled={submitting} className="btn-primary">
          {submitting ? "Connecting..." : "Save connection"}
        </button>
      </form>
    </div>
  );
}
