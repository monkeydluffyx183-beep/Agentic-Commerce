"use client";

import { useEffect, useState } from "react";
import { useMerchant } from "@/lib/merchant-context";
import { api, ApiError } from "@/lib/api";
import { ErrorBanner, SuccessBanner } from "@/components/ErrorBanner";
import { StatusBadge } from "@/components/StatusBadge";
import { formatDate, formatMoney } from "@/lib/format";
import {
  Campaign,
  CustomerSegments,
  GrowthInsights,
  MetricsSnapshotResponse,
} from "@/lib/types";

const CAMPAIGN_TONE: Record<string, string> = {
  draft: "border-amber-200 dark:border-amber-900/60",
  admin_approved: "border-amber-200 dark:border-amber-900/60",
  active: "border-green-200 dark:border-green-900/60",
  rejected: "border-red-200 dark:border-red-900/60",
  failed: "border-red-200 dark:border-red-900/60",
  reversed: "border-zinc-200 dark:border-zinc-800",
};

const CAMPAIGN_BANNER_TONE: Record<string, string> = {
  draft: "bg-amber-50/70 dark:bg-amber-950/30",
  admin_approved: "bg-amber-50/70 dark:bg-amber-950/30",
  active: "bg-green-50/60 dark:bg-green-950/20",
  rejected: "bg-red-50/70 dark:bg-red-950/30",
  failed: "bg-red-50/70 dark:bg-red-950/30",
  reversed: "bg-zinc-50 dark:bg-zinc-900/40",
};

const CAMPAIGN_TEXT_TONE: Record<string, string> = {
  draft: "text-amber-800 dark:text-amber-300",
  admin_approved: "text-amber-800 dark:text-amber-300",
  active: "text-green-800 dark:text-green-300",
  rejected: "text-red-800 dark:text-red-300",
  failed: "text-red-800 dark:text-red-300",
  reversed: "text-zinc-600 dark:text-zinc-400",
};

export default function GrowthPage() {
  const { selected } = useMerchant();
  const [insights, setInsights] = useState<GrowthInsights | null>(null);
  const [segments, setSegments] = useState<CustomerSegments | null>(null);
  const [campaigns, setCampaigns] = useState<Campaign[]>([]);
  const [snapshotHistory, setSnapshotHistory] = useState<MetricsSnapshotResponse["history"]>([]);
  const [loading, setLoading] = useState(true);
  const [error, setError] = useState<string | null>(null);
  const [success, setSuccess] = useState<string | null>(null);
  const [busyCampaignId, setBusyCampaignId] = useState<string | null>(null);

  async function load() {
    setLoading(true);
    setError(null);
    try {
      const [insightsRes, segmentsRes, campaignsRes] = await Promise.all([
        api.get<GrowthInsights>("/api/growth/insights"),
        api.get<CustomerSegments>("/api/growth/customer-segments"),
        api.get<Campaign[]>("/api/growth/campaigns"),
      ]);
      setInsights(insightsRes);
      setSegments(segmentsRes);
      setCampaigns(campaignsRes);
    } catch (err) {
      setError(err instanceof ApiError ? err.message : "Failed to load growth data");
    } finally {
      setLoading(false);
    }
  }

  useEffect(() => {
    load();
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [selected?.id]);

  async function onDecide(campaignId: string, approve: boolean) {
    setBusyCampaignId(campaignId);
    setError(null);
    setSuccess(null);
    try {
      await api.post<Campaign>(`/api/growth/campaigns/${campaignId}/decide`, { approve });
      setSuccess(approve ? "Campaign approved." : "Campaign rejected.");
      await load();
    } catch (err) {
      setError(err instanceof ApiError ? err.message : "Failed to decide campaign");
    } finally {
      setBusyCampaignId(null);
    }
  }

  async function onLaunch(campaignId: string) {
    setBusyCampaignId(campaignId);
    setError(null);
    setSuccess(null);
    try {
      const launched = await api.post<Campaign>(`/api/growth/campaigns/${campaignId}/launch`);
      setSuccess(
        launched.shopify_discount_code
          ? `Campaign launched. Discount code: ${launched.shopify_discount_code}`
          : "Campaign launched."
      );
      await load();
    } catch (err) {
      setError(err instanceof ApiError ? err.message : "Failed to launch campaign");
    } finally {
      setBusyCampaignId(null);
    }
  }

  async function onReverse(campaignId: string) {
    setBusyCampaignId(campaignId);
    setError(null);
    setSuccess(null);
    try {
      await api.post<Campaign>(`/api/growth/campaigns/${campaignId}/reverse`);
      setSuccess("Campaign reversed — the discount code no longer works.");
      await load();
    } catch (err) {
      setError(err instanceof ApiError ? err.message : "Failed to reverse campaign");
    } finally {
      setBusyCampaignId(null);
    }
  }

  async function onDelete(campaignId: string) {
    setBusyCampaignId(campaignId);
    setError(null);
    setSuccess(null);
    try {
      await api.delete(`/api/growth/campaigns/${campaignId}`);
      setSuccess("Campaign deleted.");
      await load();
    } catch (err) {
      setError(err instanceof ApiError ? err.message : "Failed to delete campaign");
    } finally {
      setBusyCampaignId(null);
    }
  }

  async function onCaptureSnapshot() {
    setError(null);
    setSuccess(null);
    try {
      const res = await api.get<MetricsSnapshotResponse>("/api/growth/metrics-snapshot");
      setSnapshotHistory(res.history);
      setSuccess("Metrics snapshot recorded.");
    } catch (err) {
      setError(err instanceof ApiError ? err.message : "Failed to record metrics snapshot");
    }
  }

  return (
    <div className="max-w-4xl space-y-6">
      <div>
        <h1 className="text-2xl font-semibold text-zinc-900 dark:text-zinc-50">
          Growth
        </h1>
        <p className="mt-1 text-sm text-zinc-500">
          Insights and campaigns from your merchant-companion agent for{" "}
          {selected?.name ?? "this merchant"}. Nothing here reaches Shopify until
          you approve and launch it.
        </p>
      </div>

      <ErrorBanner message={error} />
      <SuccessBanner message={success} />

      {loading ? (
        <p className="text-sm text-zinc-500">Loading growth data...</p>
      ) : (
        <>
          <div className="card space-y-4">
            <h2 className="text-lg font-medium">Insights</h2>
            {insights ? (
              <div className="grid grid-cols-1 gap-4 sm:grid-cols-2">
                {(
                  [
                    ["Current period", insights.current_period],
                    ["Prior period", insights.prior_period],
                  ] as const
                ).map(([label, period]) => (
                  <div key={label} className="rounded-md border border-zinc-200 p-3 dark:border-zinc-800">
                    <p className="text-xs font-medium uppercase tracking-wide text-zinc-500">
                      {label} (last {insights.window_days}d)
                    </p>
                    <p className="mt-1 text-xl font-semibold">
                      {formatMoney(period.revenue, "INR")}
                    </p>
                    <p className="text-xs text-zinc-500">
                      {period.order_count} orders · AOV {formatMoney(period.aov, "INR")}
                    </p>
                  </div>
                ))}
              </div>
            ) : (
              <p className="text-sm text-zinc-500">No insights yet.</p>
            )}
            <button className="btn-secondary text-xs" onClick={onCaptureSnapshot}>
              Record metrics snapshot
            </button>
            {snapshotHistory.length > 0 && (
              <table className="table-base">
                <thead>
                  <tr>
                    <th>Period</th>
                    <th>Revenue</th>
                    <th>Orders</th>
                    <th>AOV</th>
                    <th>Source</th>
                  </tr>
                </thead>
                <tbody>
                  {snapshotHistory.map((s) => (
                    <tr key={s.id}>
                      <td className="text-xs">
                        {formatDate(s.period_start)} – {formatDate(s.period_end)}
                      </td>
                      <td>{formatMoney(s.revenue, "INR")}</td>
                      <td>{s.order_count}</td>
                      <td>{formatMoney(s.aov, "INR")}</td>
                      <td>
                        <StatusBadge status={s.source} />
                      </td>
                    </tr>
                  ))}
                </tbody>
              </table>
            )}
          </div>

          <div className="card space-y-3">
            <h2 className="text-lg font-medium">Customer segments</h2>
            {segments ? (
              <>
                <p className="text-sm text-zinc-500">
                  {segments.loyal_customer_count} of {segments.total_customers} customers count
                  as loyal (≥{segments.loyal_customer_min_orders} orders in the lookback window).
                </p>
                {segments.loyal_customers.length > 0 && (
                  <table className="table-base">
                    <thead>
                      <tr>
                        <th>Customer</th>
                        <th>Orders</th>
                        <th>Total spent</th>
                      </tr>
                    </thead>
                    <tbody>
                      {segments.loyal_customers.map((c) => (
                        <tr key={c.customer_id}>
                          <td>{c.display_name ?? c.email ?? c.customer_id}</td>
                          <td>{c.orders_count}</td>
                          <td>{formatMoney(c.total_spent, "INR")}</td>
                        </tr>
                      ))}
                    </tbody>
                  </table>
                )}
              </>
            ) : (
              <p className="text-sm text-zinc-500">No segment data yet.</p>
            )}
          </div>

          <div className="card space-y-3">
            <h2 className="text-lg font-medium">Campaigns</h2>
            <p className="text-xs text-zinc-500">
              Proposed by the merchant-companion agent via chat. A draft only becomes
              a real Shopify discount code after you approve and run it below.
            </p>
            {campaigns.length === 0 ? (
              <p className="text-sm text-zinc-500">
                No campaigns yet. Chat with a merchant-companion agent to get one proposed.
              </p>
            ) : (
              <div className="space-y-3">
                {campaigns.map((c) => {
                  const busy = busyCampaignId === c.id;
                  const tone = CAMPAIGN_TONE[c.status] ?? "border-zinc-200 dark:border-zinc-800";
                  const bannerTone = CAMPAIGN_BANNER_TONE[c.status];
                  const textTone = CAMPAIGN_TEXT_TONE[c.status];
                  return (
                    <div key={c.id} className={`overflow-hidden rounded-lg border ${tone}`}>
                      <div className="border-b border-inherit px-4 py-3">
                        <div className="flex items-start justify-between gap-4">
                          <div>
                            <p className="chat-meta">Campaign</p>
                            <p className="mt-1 text-base font-semibold tracking-tight text-zinc-900 dark:text-zinc-50">
                              {c.title}
                            </p>
                          </div>
                          <div className="flex shrink-0 flex-col items-end gap-1">
                            <StatusBadge status={c.status} />
                            {c.discount_percent && (
                              <span className="tabular text-sm font-medium text-zinc-700 dark:text-zinc-300">
                                {c.discount_percent}% off
                              </span>
                            )}
                          </div>
                        </div>
                        {c.shopify_discount_code && (
                          <p className="mt-2 font-mono text-xs text-zinc-500 dark:text-zinc-400">
                            {c.shopify_discount_code}
                          </p>
                        )}
                      </div>

                      {bannerTone && (
                        <div className={`px-4 py-2.5 ${bannerTone}`}>
                          <p className={`text-xs leading-relaxed ${textTone}`}>
                            {c.status === "failed" && c.failure_reason
                              ? c.failure_reason
                              : c.rationale}
                          </p>
                        </div>
                      )}

                      <div className="flex flex-wrap items-center gap-2 px-4 py-3">
                        {c.status === "draft" && (
                          <>
                            <button
                              className="btn-primary px-3 py-1.5 text-xs"
                              disabled={busy}
                              onClick={() => onDecide(c.id, true)}
                            >
                              Approve
                            </button>
                            <button
                              className="btn-secondary px-3 py-1.5 text-xs"
                              disabled={busy}
                              onClick={() => onDecide(c.id, false)}
                            >
                              Reject
                            </button>
                          </>
                        )}
                        {c.status === "admin_approved" && (
                          <button
                            className="btn-primary px-3 py-1.5 text-xs"
                            disabled={busy}
                            onClick={() => onLaunch(c.id)}
                          >
                            {busy ? "Running…" : "Run campaign"}
                          </button>
                        )}
                        {c.status === "active" && (
                          <button
                            className="btn-secondary px-3 py-1.5 text-xs"
                            disabled={busy}
                            onClick={() => onReverse(c.id)}
                          >
                            {busy ? "Reversing…" : "Reverse campaign"}
                          </button>
                        )}
                        {(c.status === "draft" ||
                          c.status === "rejected" ||
                          c.status === "failed") && (
                          <button
                            className="ml-auto text-[11px] font-medium text-red-600 hover:text-red-800 dark:text-red-400 dark:hover:text-red-300"
                            disabled={busy}
                            onClick={() => onDelete(c.id)}
                          >
                            Delete
                          </button>
                        )}
                      </div>
                    </div>
                  );
                })}
              </div>
            )}
          </div>

        </>
      )}
    </div>
  );
}
