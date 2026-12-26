"use client";

import { useEffect, useState } from "react";
import { api, ApiError } from "@/lib/api";
import { useAuth } from "@/lib/auth-context";
import { useMerchant } from "@/lib/merchant-context";
import { ErrorBanner } from "@/components/ErrorBanner";
import { StatusBadge } from "@/components/StatusBadge";
import { formatDate } from "@/lib/format";
import { SupportTicket, SupportTicketList, SupportTicketStatus } from "@/lib/types";

// Support ticket queue. Admins see their merchants' escalated tickets (the
// human inbox support/policy.py feeds); customers see only their own. The
// split is enforced server-side (api/app/routes/support.py) -- this page
// just renders whichever list the API returns for the signed-in account.
// Resolving is admin-only here too, but the real gate is current_admin +
// the ticket state machine in support/service.py:update_ticket.
export default function SupportPage() {
  const { user } = useAuth();
  const { selectedId } = useMerchant();
  const isAdmin = user?.role === "admin";

  const [tickets, setTickets] = useState<SupportTicket[]>([]);
  const [statusFilter, setStatusFilter] = useState("");
  const [selected, setSelected] = useState<SupportTicket | null>(null);
  const [resolutionNote, setResolutionNote] = useState("");
  const [nextStatus, setNextStatus] = useState<SupportTicketStatus>("resolved");
  const [error, setError] = useState<string | null>(null);
  const [loading, setLoading] = useState(true);
  const [saving, setSaving] = useState(false);

  async function load() {
    setLoading(true);
    setError(null);
    const params = new URLSearchParams();
    if (statusFilter) params.set("status", statusFilter);
    if (isAdmin && selectedId) params.set("merchant_id", selectedId);
    const qs = params.toString();
    try {
      const data = await api.get<SupportTicketList>(`/api/support/tickets${qs ? `?${qs}` : ""}`);
      setTickets(data.tickets);
      if (selected) {
        const fresh = data.tickets.find((t) => t.ticket_id === selected.ticket_id);
        if (fresh) setSelected(fresh);
      }
    } catch (err) {
      setError(err instanceof ApiError ? err.message : "Failed to load support tickets");
    } finally {
      setLoading(false);
    }
  }

  useEffect(() => {
    load();
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [statusFilter, selectedId, isAdmin]);

  async function saveUpdate() {
    if (!selected) return;
    setSaving(true);
    setError(null);
    try {
      const updated = await api.patch<SupportTicket>(`/api/support/tickets/${selected.ticket_id}`, {
        status: nextStatus,
        resolution_note: resolutionNote || null,
      });
      setSelected(updated);
      await load();
    } catch (err) {
      setError(err instanceof ApiError ? err.message : "Failed to update ticket");
    } finally {
      setSaving(false);
    }
  }

  return (
    <div className="space-y-6">
      <div className="flex items-center justify-between">
        <div>
          <h1 className="text-2xl font-semibold text-zinc-900 dark:text-zinc-50">Support tickets</h1>
          <p className="mt-1 text-sm text-zinc-500">
            {isAdmin
              ? "Conversations the support agent escalated, plus tickets raised directly. Only you can resolve these — agents never do."
              : "Your support conversations with the store. Escalated questions appear here with their status."}
          </p>
        </div>
        <select
          className="field-input w-44"
          value={statusFilter}
          onChange={(e) => setStatusFilter(e.target.value)}
          aria-label="Filter by status"
        >
          <option value="">All statuses</option>
          <option value="open">Open</option>
          <option value="in_progress">In progress</option>
          <option value="resolved">Resolved</option>
          <option value="closed">Closed</option>
        </select>
      </div>

      <ErrorBanner message={error} />

      <div className="grid gap-6 lg:grid-cols-2">
        <div className="card p-0">
          {loading ? (
            <p className="p-6 text-sm text-zinc-500">Loading tickets...</p>
          ) : tickets.length === 0 ? (
            <p className="p-6 text-sm text-zinc-500">
              No tickets{statusFilter ? " with this status" : ""} yet. Escalated support
              questions and tickets raised via the support agent land here.
            </p>
          ) : (
            <table className="table-base">
              <thead>
                <tr>
                  <th>Ticket</th>
                  <th>Intent</th>
                  <th>Priority</th>
                  <th>Status</th>
                </tr>
              </thead>
              <tbody>
                {tickets.map((t) => (
                  <tr
                    key={t.ticket_id}
                    className={`cursor-pointer ${selected?.ticket_id === t.ticket_id ? "bg-zinc-100 dark:bg-zinc-800" : ""}`}
                    onClick={() => {
                      setSelected(t);
                      setResolutionNote(t.resolution_note ?? "");
                      setNextStatus(t.status === "open" ? "in_progress" : t.status);
                    }}
                  >
                    <td>
                      <div className="font-medium text-zinc-900 dark:text-zinc-50">
                        {t.subject || t.message.slice(0, 60)}
                      </div>
                      <div className="text-xs text-zinc-500">
                        {t.source_action === "ESCALATE" ? "Escalated by support agent" : "Raised directly"} ·{" "}
                        {formatDate(t.created_at)}
                      </div>
                    </td>
                    <td>{t.intent_label}</td>
                    <td className="capitalize">{t.priority}</td>
                    <td>
                      <StatusBadge status={t.status} />
                    </td>
                  </tr>
                ))}
              </tbody>
            </table>
          )}
        </div>

        <div className="card space-y-4">
          {selected ? (
            <>
              <div className="flex items-start justify-between gap-3">
                <div>
                  <h2 className="font-semibold text-zinc-900 dark:text-zinc-50">
                    {selected.subject || "Support ticket"}
                  </h2>
                  <p className="mt-0.5 text-xs text-zinc-500">
                    {selected.intent_label}
                    {selected.intent_confidence != null &&
                      ` · classifier confidence ${selected.intent_confidence.toFixed(2)}`}
                    {selected.order_id && ` · order ${selected.order_id}`}
                  </p>
                </div>
                <StatusBadge status={selected.status} />
              </div>

              <div>
                <p className="field-label">Customer message</p>
                <p className="whitespace-pre-wrap rounded-lg bg-zinc-50 p-3 text-sm text-zinc-800 dark:bg-zinc-900 dark:text-zinc-100">
                  {selected.message}
                </p>
              </div>

              {selected.policy_reason && (
                <div>
                  <p className="field-label">Why this needs a human</p>
                  <p className="text-sm text-zinc-700 dark:text-zinc-200">{selected.policy_reason}</p>
                </div>
              )}

              {selected.resolution_note && (
                <div>
                  <p className="field-label">Resolution note</p>
                  <p className="whitespace-pre-wrap text-sm text-zinc-700 dark:text-zinc-200">
                    {selected.resolution_note}
                  </p>
                </div>
              )}

              {isAdmin && selected.status !== "closed" && (
                <div className="space-y-3 border-t border-zinc-200 pt-4 dark:border-zinc-800">
                  <div>
                    <label className="field-label" htmlFor="ticket-status">Move ticket to</label>
                    <select
                      id="ticket-status"
                      className="field-input"
                      value={nextStatus}
                      onChange={(e) => setNextStatus(e.target.value as SupportTicketStatus)}
                    >
                      <option value="in_progress">In progress</option>
                      <option value="resolved">Resolved</option>
                      <option value="closed">Closed</option>
                    </select>
                  </div>
                  <div>
                    <label className="field-label" htmlFor="ticket-note">Resolution note</label>
                    <textarea
                      id="ticket-note"
                      className="field-input min-h-24"
                      value={resolutionNote}
                      onChange={(e) => setResolutionNote(e.target.value)}
                      placeholder="What did you do, and what should the customer expect?"
                    />
                  </div>
                  <button type="button" className="btn-primary" disabled={saving} onClick={saveUpdate}>
                    {saving ? "Saving..." : "Update ticket"}
                  </button>
                </div>
              )}
            </>
          ) : (
            <p className="text-sm text-zinc-500">
              Select a ticket to see the customer&apos;s message, the intent the support agent
              classified, and why it was escalated.
            </p>
          )}
        </div>
      </div>
    </div>
  );
}
