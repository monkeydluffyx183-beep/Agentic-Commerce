"use client";

import Link from "next/link";
import { useEffect, useState } from "react";
import { api, ApiError } from "@/lib/api";
import { ErrorBanner } from "@/components/ErrorBanner";
import { StatusBadge } from "@/components/StatusBadge";
import { formatDate, formatMoney } from "@/lib/format";
import { Approval } from "@/lib/types";

export default function ApprovalsPage() {
  const [approvals, setApprovals] = useState<Approval[]>([]);
  const [statusFilter, setStatusFilter] = useState("pending");
  const [error, setError] = useState<string | null>(null);
  const [loading, setLoading] = useState(true);

  useEffect(() => {
    let cancelled = false;
    setLoading(true);
    setError(null);
    const query = statusFilter ? `?status=${encodeURIComponent(statusFilter)}` : "";
    api
      .get<Approval[]>(`/api/approvals${query}`)
      .then((list) => {
        if (!cancelled) setApprovals(list);
      })
      .catch((err) => {
        if (!cancelled) {
          setError(err instanceof ApiError ? err.message : "Failed to load approvals");
        }
      })
      .finally(() => {
        if (!cancelled) setLoading(false);
      });
    return () => {
      cancelled = true;
    };
  }, [statusFilter]);

  return (
    <div className="space-y-6">
      <div className="flex items-center justify-between">
        <div>
          <h1 className="text-2xl font-semibold text-zinc-900 dark:text-zinc-50">
            Approvals
          </h1>
          <p className="mt-1 text-sm text-zinc-500">
            Purchases requiring user approval before payment.
          </p>
        </div>
        <select
          className="field-input w-40"
          value={statusFilter}
          onChange={(e) => setStatusFilter(e.target.value)}
        >
          <option value="pending">Pending</option>
          <option value="approved">Approved</option>
          <option value="rejected">Rejected</option>
          <option value="">All</option>
        </select>
      </div>

      <ErrorBanner message={error} />

      <div className="card p-0">
        <table className="table-base">
          <thead>
            <tr>
              <th>Merchant</th>
              <th>Product</th>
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
            ) : approvals.length === 0 ? (
              <tr>
                <td colSpan={6} className="text-zinc-500">
                  No approvals found.
                </td>
              </tr>
            ) : (
              approvals.map((a) => (
                <tr key={a.id}>
                  <td>{a.merchant_name ?? a.merchant_id ?? "—"}</td>
                  <td>{a.product_name ?? a.line_items?.[0]?.product_name ?? a.line_items?.[0]?.title ?? "—"}</td>
                  <td>{formatMoney(a.total_amount ?? a.amount, a.currency)}</td>
                  <td>
                    <StatusBadge status={a.status} />
                  </td>
                  <td>{formatDate(a.created_at)}</td>
                  <td>
                    <Link
                      href={`/dashboard/approvals/${a.id}`}
                      className="text-sm font-medium text-blue-600 hover:underline dark:text-blue-400"
                    >
                      Review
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
