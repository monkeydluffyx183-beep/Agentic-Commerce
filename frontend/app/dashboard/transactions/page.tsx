"use client";

import Link from "next/link";
import { useEffect, useState } from "react";
import { useMerchant } from "@/lib/merchant-context";
import { api, ApiError } from "@/lib/api";
import { ErrorBanner } from "@/components/ErrorBanner";
import { StatusBadge } from "@/components/StatusBadge";
import { formatDate, formatMoney } from "@/lib/format";
import { TransactionSummary } from "@/lib/types";

export default function TransactionsPage() {
  const { selected } = useMerchant();
  const [transactions, setTransactions] = useState<TransactionSummary[]>([]);
  const [statusFilter, setStatusFilter] = useState("");
  const [error, setError] = useState<string | null>(null);
  const [loading, setLoading] = useState(true);

  useEffect(() => {
    let cancelled = false;
    setLoading(true);
    setError(null);
    const query = new URLSearchParams();
    if (statusFilter) query.set("status", statusFilter);
    if (selected?.id) query.set("merchant_id", selected.id);
    const qs = query.toString();
    api
      .get<TransactionSummary[]>(`/api/transactions${qs ? `?${qs}` : ""}`)
      .then((list) => {
        if (!cancelled) setTransactions(list);
      })
      .catch((err) => {
        if (!cancelled) {
          setError(err instanceof ApiError ? err.message : "Failed to load transactions");
        }
      })
      .finally(() => {
        if (!cancelled) setLoading(false);
      });
    return () => {
      cancelled = true;
    };
  }, [statusFilter, selected?.id]);

  return (
    <div className="space-y-6">
      <div className="flex items-center justify-between">
        <div>
          <h1 className="text-2xl font-semibold text-zinc-900 dark:text-zinc-50">
            Transactions
          </h1>
          <p className="mt-1 text-sm text-zinc-500">
            Checkout/order lifecycle for {selected?.name ?? "all merchants"}.
          </p>
        </div>
        <select
          className="field-input w-48"
          value={statusFilter}
          onChange={(e) => setStatusFilter(e.target.value)}
        >
          <option value="">All statuses</option>
          <option value="created">Created</option>
          <option value="awaiting_approval">Awaiting approval</option>
          <option value="approved">Approved</option>
          <option value="payment_pending">Payment pending</option>
          <option value="paid">Paid</option>
          <option value="payment_failed">Payment failed</option>
          <option value="expired">Expired</option>
          <option value="cancelled">Cancelled</option>
        </select>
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
                  No transactions found.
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
