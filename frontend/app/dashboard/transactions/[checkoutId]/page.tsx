"use client";

import { useEffect, useState } from "react";
import { useParams, useRouter } from "next/navigation";
import { api, ApiError } from "@/lib/api";
import { ErrorBanner } from "@/components/ErrorBanner";
import { StatusBadge } from "@/components/StatusBadge";
import { Timeline } from "@/components/Timeline";
import { KeyValueSection } from "@/components/KeyValueSection";
import { formatMoney } from "@/lib/format";
import { TransactionDetail } from "@/lib/types";

/**
 * prompt.md §44: User / Agent / Merchant / Checkout / Amount / Policy /
 * Approval / Shopify state / Razorpay state, plus a vertical timeline
 * rendered from the real `timeline` array on GET /api/transactions/{id}.
 * Section field names are read defensively (see lib/types.ts comment on
 * TransactionDetail) since the contract only promises "full detail" without
 * pinning exact keys -- reconcile against the real response once available.
 */
export default function TransactionDetailPage() {
  const params = useParams<{ checkoutId: string }>();
  const router = useRouter();
  const [detail, setDetail] = useState<TransactionDetail | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [loading, setLoading] = useState(true);

  useEffect(() => {
    let cancelled = false;
    setLoading(true);
    setError(null);
    api
      .get<TransactionDetail>(`/api/transactions/${params.checkoutId}`)
      .then((d) => {
        if (!cancelled) setDetail(d);
      })
      .catch((err) => {
        if (!cancelled) {
          setError(err instanceof ApiError ? err.message : "Failed to load transaction");
        }
      })
      .finally(() => {
        if (!cancelled) setLoading(false);
      });
    return () => {
      cancelled = true;
    };
  }, [params.checkoutId]);

  if (loading) {
    return <p className="text-sm text-zinc-500">Loading transaction...</p>;
  }

  if (!detail) {
    return <ErrorBanner message={error ?? "Transaction not found"} />;
  }

  const amount = detail.amount ?? detail.total_amount ?? detail.checkout?.total_amount;
  const currency =
    detail.currency ?? (detail.checkout?.currency as string | undefined);
  const shopifyState = detail.shopify ?? detail.shopify_state;
  const razorpayState = detail.razorpay ?? detail.razorpay_state;

  return (
    <div className="max-w-4xl space-y-6">
      <button
        onClick={() => router.push("/dashboard/transactions")}
        className="text-sm text-zinc-500 hover:underline"
      >
        ← Back to transactions
      </button>

      <div className="flex items-center justify-between">
        <div>
          <h1 className="text-2xl font-semibold text-zinc-900 dark:text-zinc-50">
            Transaction {detail.checkout_id}
          </h1>
          <p className="mt-1 text-sm text-zinc-500">
            {formatMoney(amount as number | undefined, currency)}
          </p>
        </div>
        <StatusBadge status={detail.status} />
      </div>

      <ErrorBanner message={error} />

      <div className="grid grid-cols-1 gap-4 sm:grid-cols-2">
        <KeyValueSection title="User" data={detail.user} />
        <KeyValueSection title="Agent" data={detail.agent} />
        <KeyValueSection title="Merchant" data={detail.merchant} />
        <KeyValueSection title="Checkout" data={detail.checkout} />
        <KeyValueSection title="Policy" data={detail.policy} />
        <KeyValueSection title="Approval" data={detail.approval} />
        <KeyValueSection title="Shopify state" data={shopifyState} />
        <KeyValueSection title="Razorpay state" data={razorpayState} />
      </div>

      <div className="card">
        <h2 className="text-lg font-medium">Timeline</h2>
        <div className="mt-4">
          <Timeline events={detail.timeline ?? []} />
        </div>
      </div>
    </div>
  );
}
