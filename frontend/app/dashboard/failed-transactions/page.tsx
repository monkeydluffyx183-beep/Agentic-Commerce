"use client";

import Link from "next/link";
import { useEffect, useState } from "react";
import { useMerchant } from "@/lib/merchant-context";
import { api, ApiError } from "@/lib/api";
import { ErrorBanner } from "@/components/ErrorBanner";
import { StatusBadge } from "@/components/StatusBadge";
import { formatDate, formatMoney } from "@/lib/format";
import { TransactionSummary } from "@/lib/types";

const FAILED_STATUSES = ["payment_failed", "expired", "cancelled"];

export default function FailedTransactionsPage() {
  const { selected } = useMerchant();
  const [transactions, setTransactions] = useState<TransactionSummary[]>([]);
  const [error, setError] = useState<string | null>(null);
  const [loading, setLoading] = useState(true);

  useEffect(() => {
    let cancelled = false;
    setLoading(true);
    setError(null);

    async function load() {
      try {
        const query = new URLSearchParams();
        if (selected?.id) query.set("merchant_id", selected.id);

        // The contract's list endpoint takes a single `status` value, so a
        // dedicated "failed" view is built by querying each failure status
        // and merging -- no separate backend filter is assumed to exist.
        const results = await Promise.all(
          FAILED_STATUSES.map((status) => {
            const q = new URLSearchParams(query);
            q.set("status", status);
            return api
              .get<TransactionSummary[]>(`/api/transactions?${q.toString()}`)
              .catch(() => [] as TransactionSummary[]);
          })
        );
        if (!cancelled) {
          const merged = results.flat();
          merged.sort(
            (a, b) => new Date(b.created_at).getTime() - new Date(a.created_at).getTime()
          );
          setTransactions(merged);
        }
      } catch (err) {
        if (!cancelled) {
          setError(err instanceof ApiError ? err.message : "Failed to load transactions");
        }
      } finally {
        if (!cancelled) setLoading(false);
      }
    }

    load();
    return () => {
      cancelled = true;
    };
  }, [selected?.id]);

  return (
    <div className="space-y-6">
      <div>
        <h1 className="text-2xl font-semibold text-zinc-900 dark:text-zinc-50">
          Failed transactions
        </h1>
        <p className="mt-1 text-sm text-zinc-500">
          Payment failures, expirations, and cancellations for{" "}
          {selected?.name ?? "all merchants"}.
        </p>
      </div>

      <ErrorBanner message={error} />

      <div className="card p-0">
        <table className="table-base">
          <thead>
            <tr>
              <th>Checkout ID</th>
              <th>Merchant</th>
              <th>Total</th>
              <th>Status</th>
              <th>Created</th>
              <th></th>
            </tr>
          </thead>
          <tbody>
            {loading ? (
              <tr>
                <td colSpan={6} className="text-zinc-500">
                  Loading...
                </td>
              </tr>
            ) : transactions.length === 0 ? (
              <tr>
                <td colSpan={6} className="text-zinc-500">
                  No failed transactions.
                </td>
              </tr>
            ) : (
              transactions.map((t) => (
                <tr key={t.checkout_id}>
                  <td className="font-mono text-xs">{t.checkout_id}</td>
                  <td>{t.merchant_name}</td>
                  <td>{formatMoney(t.total_amount, t.currency)}</td>
                  <td>
                    <StatusBadge status={t.status} />
                  </td>
                  <td>{formatDate(t.created_at)}</td>
                  <td>
                    <Link
                      href={`/dashboard/transactions/${t.checkout_id}`}
                      className="text-sm font-medium text-blue-600 hover:underline dark:text-blue-400"
                    >
                      View
                    </Link>
                  </td>
                </tr>
              ))
            )}
          </tbody>
        </table>
      </div>
    </div>
  );
}
