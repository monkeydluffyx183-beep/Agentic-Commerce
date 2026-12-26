"use client";

import { FormEvent, useEffect, useState } from "react";
import { useMerchant } from "@/lib/merchant-context";
import { api, ApiError } from "@/lib/api";
import { ErrorBanner } from "@/components/ErrorBanner";
import { formatDate } from "@/lib/format";
import { auditActionLabel } from "@/lib/audit-labels";
import { AuditEvent } from "@/lib/types";

const RESULT_TONE: Record<string, string> = {
  success: "text-green-700 dark:text-green-400",
  failure: "text-red-700 dark:text-red-400",
  denied: "text-red-700 dark:text-red-400",
};

export default function AuditPage() {
  const { selected } = useMerchant();
  const [events, setEvents] = useState<AuditEvent[]>([]);
  const [resourceId, setResourceId] = useState("");
  const [limit, setLimit] = useState(100);
  const [error, setError] = useState<string | null>(null);
  const [loading, setLoading] = useState(true);

  async function load() {
    setLoading(true);
    setError(null);
    try {
      const query = new URLSearchParams();
      if (selected?.id) query.set("merchant_id", selected.id);
      if (resourceId) query.set("resource_id", resourceId);
      query.set("limit", String(limit));
      const list = await api.get<AuditEvent[]>(`/api/audit?${query.toString()}`);
      setEvents(list);
    } catch (err) {
      setError(err instanceof ApiError ? err.message : "Failed to load audit events");
    } finally {
      setLoading(false);
    }
  }

  useEffect(() => {
    load();
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [selected?.id]);

  function onSubmitFilter(e: FormEvent) {
    e.preventDefault();
    load();
  }

  return (
    <div className="space-y-6">
      <div>
        <h1 className="text-2xl font-semibold text-zinc-900 dark:text-zinc-50">
          Audit
        </h1>
        <p className="mt-1 text-sm text-zinc-500">
          Raw AuditEvent ledger for {selected?.name ?? "all merchants"}.
        </p>
      </div>

      <ErrorBanner message={error} />

      <form onSubmit={onSubmitFilter} className="card flex flex-wrap items-end gap-4">
        <div>
          <label className="field-label">Resource ID</label>
          <input
            className="field-input w-64"
            value={resourceId}
            onChange={(e) => setResourceId(e.target.value)}
            placeholder="checkout_id, order_id, ..."
          />
        </div>
        <div>
          <label className="field-label">Limit</label>
          <input
            type="number"
            className="field-input w-24"
            value={limit}
            min={1}
            max={1000}
            onChange={(e) => setLimit(Number(e.target.value))}
          />
        </div>
        <button type="submit" className="btn-secondary">
          Apply
        </button>
      </form>

      <div className="card p-0">
        <table className="table-base">
          <thead>
            <tr>
              <th>Timestamp</th>
              <th>Action</th>
              <th>Resource</th>
              <th>Source</th>
              <th>Policy</th>
              <th>Result</th>
            </tr>
          </thead>
          <tbody>
            {loading ? (
              <tr>
                <td colSpan={6} className="text-zinc-500">
                  Loading...
                </td>
              </tr>
            ) : events.length === 0 ? (
              <tr>
                <td colSpan={6} className="text-zinc-500">
                  No audit events found.
                </td>
              </tr>
            ) : (
              events.map((event) => (
                <tr key={event.id ?? `${event.action}-${event.timestamp}`}>
                  <td className="whitespace-nowrap text-xs">{formatDate(event.timestamp)}</td>
                  <td>{auditActionLabel(event.action)}</td>
                  <td className="font-mono text-xs">
                    {event.resource_type ? `${event.resource_type}:` : ""}
                    {event.resource_id ?? "—"}
                  </td>
                  <td className="text-xs text-zinc-500">{event.source ?? "—"}</td>
                  <td className="text-xs text-zinc-500">
                    {event.policy_decision ?? "—"}
                    {event.policy_version ? ` (v${event.policy_version})` : ""}
                  </td>
                  <td className={`text-xs font-medium ${RESULT_TONE[event.result ?? ""] ?? "text-zinc-500"}`}>
                    {event.result ?? "—"}
                    {event.failure_reason ? `: ${event.failure_reason}` : ""}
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
