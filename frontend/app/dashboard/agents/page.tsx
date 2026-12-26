"use client";

import { FormEvent, useEffect, useState } from "react";
import { useMerchant } from "@/lib/merchant-context";
import { api, ApiError } from "@/lib/api";
import { ErrorBanner, SuccessBanner } from "@/components/ErrorBanner";
import { StatusBadge } from "@/components/StatusBadge";
import { formatDate } from "@/lib/format";
import { Agent, AgentGrant, CustomerSummary } from "@/lib/types";

const SCOPE_OPTIONS = [
  "catalog:read",
  "inventory:read",
  "cart:read",
  "cart:write",
  "checkout:create",
  "payment:request",
  "orders:read",
  "profile:read",
  "analytics:read",
  "campaign:write",
  "data:seed_write",
  "approval:read",
  "approval:decide",
];

/** Scopes that need a spelled-out warning before an admin ticks the box. */
const SCOPE_WARNINGS: Record<string, string> = {
  "approval:decide":
    "Lets this agent approve its own purchases without the dashboard. Only grant to an agent a person drives directly (their own Claude/ChatGPT client) — never to an agent assigned to a customer.",
  "data:seed_write":
    "Lets this agent create synthetic orders/customers in the connected Shopify store.",
};

export default function AgentsPage() {
  const { selected } = useMerchant();
  const [agents, setAgents] = useState<Agent[]>([]);
  const [grants, setGrants] = useState<Record<string, AgentGrant[]>>({});
  const [error, setError] = useState<string | null>(null);
  const [success, setSuccess] = useState<string | null>(null);
  const [loading, setLoading] = useState(true);
  const [submitting, setSubmitting] = useState(false);

  const [newAgentName, setNewAgentName] = useState("");
  const [newAgentDescription, setNewAgentDescription] = useState("");
  const [newAgentKind, setNewAgentKind] = useState<"shopper" | "merchant_companion" | "support">("shopper");

  const [grantAgentId, setGrantAgentId] = useState<string | null>(null);
  const [scopes, setScopes] = useState<string[]>(["catalog:read", "cart:write"]);
  const [maxTransactionAmount, setMaxTransactionAmount] = useState("");
  const [dailySpendLimit, setDailySpendLimit] = useState("");
  const [approvalThreshold, setApprovalThreshold] = useState("");
  const [expiresAt, setExpiresAt] = useState("");
  const [issuedToken, setIssuedToken] = useState<string | null>(null);

  // Customer assignment: an admin lets a shopper use this agent. Mechanically
  // an AgentGrant whose user_id is the CUSTOMER, so the customer's own policy
  // and approvals apply (see api/app/routes/agents.py:assign_customer).
  const [customers, setCustomers] = useState<CustomerSummary[]>([]);
  const [assignAgentId, setAssignAgentId] = useState<string | null>(null);
  const [assignUserId, setAssignUserId] = useState("");

  async function loadAgents() {
    setLoading(true);
    setError(null);
    try {
      const list = await api.get<Agent[]>("/api/agents");
      setAgents(list);
      const grantEntries = await Promise.all(
        list.map(async (a) => {
          try {
            const g = await api.get<AgentGrant[]>(`/api/agents/${a.id}/grants`);
            return [a.id, g] as const;
          } catch {
            return [a.id, []] as const;
          }
        })
      );
      setGrants(Object.fromEntries(grantEntries));
    } catch (err) {
      setError(err instanceof ApiError ? err.message : "Failed to load agents");
    } finally {
      setLoading(false);
    }
  }

  useEffect(() => {
    loadAgents();
    api
      .get<CustomerSummary[]>("/api/agents/customers")
      .then(setCustomers)
      .catch(() => setCustomers([]));
  }, []);

  async function onAssign(e: FormEvent) {
    e.preventDefault();
    if (!assignAgentId || !assignUserId) return;
    setSubmitting(true);
    setError(null);
    setSuccess(null);
    try {
      const res = await api.post<{ already_assigned: boolean; customer: { email: string } }>(
        `/api/agents/${assignAgentId}/assign`,
        { user_id: assignUserId }
      );
      setSuccess(
        res.already_assigned
          ? `${res.customer.email} already had access to this agent.`
          : `${res.customer.email} can now chat with this agent.`
      );
      setAssignAgentId(null);
      setAssignUserId("");
      await loadAgents();
    } catch (err) {
      setError(err instanceof ApiError ? err.message : "Failed to assign customer");
    } finally {
      setSubmitting(false);
    }
  }

  async function onCreateAgent(e: FormEvent) {
    e.preventDefault();
    setSubmitting(true);
    setError(null);
    setSuccess(null);
    try {
      await api.post<Agent>("/api/agents", {
        name: newAgentName,
        description: newAgentDescription || undefined,
        kind: newAgentKind,
      });
      setNewAgentName("");
      setNewAgentDescription("");
      setNewAgentKind("shopper");
      setSuccess("Agent created.");
      await loadAgents();
    } catch (err) {
      setError(err instanceof ApiError ? err.message : "Failed to create agent");
    } finally {
      setSubmitting(false);
    }
  }

  function toggleScope(scope: string) {
    setScopes((prev) =>
      prev.includes(scope) ? prev.filter((s) => s !== scope) : [...prev, scope]
    );
  }

  async function onCreateGrant(e: FormEvent) {
    e.preventDefault();
    if (!grantAgentId || !selected) return;
    setSubmitting(true);
    setError(null);
    setSuccess(null);
    setIssuedToken(null);
    try {
      const result = await api.post<{ grant_id: string; session_token: string }>(
        `/api/agents/${grantAgentId}/grants`,
        {
          merchant_id: selected.id,
          scopes,
          expires_at: expiresAt ? new Date(expiresAt).toISOString() : undefined,
          max_transaction_amount: maxTransactionAmount ? Number(maxTransactionAmount) : undefined,
          daily_spend_limit: dailySpendLimit ? Number(dailySpendLimit) : undefined,
          approval_threshold: approvalThreshold ? Number(approvalThreshold) : undefined,
        }
      );
      setIssuedToken(result.session_token);
      setSuccess("Grant created. Copy the session token now — it will not be shown again.");
      await loadAgents();
    } catch (err) {
      setError(err instanceof ApiError ? err.message : "Failed to create grant");
    } finally {
      setSubmitting(false);
    }
  }

  async function onRevoke(grantId: string) {
    setSubmitting(true);
    setError(null);
    try {
      await api.post(`/api/grants/${grantId}/revoke`);
      setSuccess("Grant revoked.");
      await loadAgents();
    } catch (err) {
      setError(err instanceof ApiError ? err.message : "Failed to revoke grant");
    } finally {
      setSubmitting(false);
    }
  }

  async function onDeleteGrant(grantId: string) {
    setSubmitting(true);
    setError(null);
    try {
      const res = await api.delete<{ outcome: "deleted" | "revoked" }>(`/api/grants/${grantId}`);
      setSuccess(
        res.outcome === "deleted"
          ? "Grant deleted."
          : "Grant has related carts/checkouts/sessions, so it was revoked instead of deleted."
      );
      await loadAgents();
    } catch (err) {
      setError(err instanceof ApiError ? err.message : "Failed to delete grant");
    } finally {
      setSubmitting(false);
    }
  }

  async function onDeleteAgent(agentId: string) {
    setSubmitting(true);
    setError(null);
    try {
      await api.delete(`/api/agents/${agentId}`);
      setSuccess("Agent deleted.");
      await loadAgents();
    } catch (err) {
      setError(err instanceof ApiError ? err.message : "Failed to delete agent — it may still have grants");
    } finally {
      setSubmitting(false);
    }
  }

  return (
    <div className="max-w-4xl space-y-6">
      <div>
        <h1 className="text-2xl font-semibold text-zinc-900 dark:text-zinc-50">
          Agents
        </h1>
        <p className="mt-1 text-sm text-zinc-500">
          Register agents and issue scoped, expiring grants for a merchant.
        </p>
      </div>

      <ErrorBanner message={error} />
      <SuccessBanner message={success} />

      {issuedToken && (
        <div className="card border-yellow-300 bg-yellow-50 dark:border-yellow-900 dark:bg-yellow-950">
          <p className="text-sm font-medium text-yellow-900 dark:text-yellow-200">
            Session token (shown once — store it now)
          </p>
          <code className="mt-2 block break-all rounded-md bg-white p-2 text-xs dark:bg-zinc-900">
            {issuedToken}
          </code>
        </div>
      )}

      <form onSubmit={onCreateAgent} className="card space-y-4">
        <h2 className="text-lg font-medium">Register a new agent</h2>
        <div>
          <label className="field-label" htmlFor="agentName">
            Name
          </label>
          <input
            id="agentName"
            required
            className="field-input"
            value={newAgentName}
            onChange={(e) => setNewAgentName(e.target.value)}
          />
        </div>
        <div>
          <label className="field-label" htmlFor="agentDescription">
            Description
          </label>
          <input
            id="agentDescription"
            className="field-input"
            value={newAgentDescription}
            onChange={(e) => setNewAgentDescription(e.target.value)}
            placeholder="Optional"
          />
        </div>
        <div>
          <label className="field-label" htmlFor="agentKind">
            Kind
          </label>
          <select
            id="agentKind"
            className="field-input"
            value={newAgentKind}
            onChange={(e) => setNewAgentKind(e.target.value as "shopper" | "merchant_companion" | "support")}
          >
            <option value="shopper">Shopper — buys on a customer&apos;s behalf</option>
            <option value="merchant_companion">
              Merchant companion — growth/revenue insights for you (see Growth page)
            </option>
            <option value="support">
              Support — answers customer questions, escalates the rest to tickets (see Support page)
            </option>
          </select>
        </div>
        <button type="submit" disabled={submitting} className="btn-primary">
          {submitting ? "Creating..." : "Create agent"}
        </button>
      </form>

      {loading ? (
        <p className="text-sm text-zinc-500">Loading agents...</p>
      ) : agents.length === 0 ? (
        <p className="text-sm text-zinc-500">No agents registered yet.</p>
      ) : (
        <div className="space-y-4">
          {agents.map((agent) => (
            <div key={agent.id} className="card space-y-3">
              <div className="flex items-center justify-between">
                <div>
                  <div className="flex items-center gap-2">
                    <h3 className="font-medium">{agent.name}</h3>
                    {agent.kind === "merchant_companion" && (
                      <span className="inline-flex rounded-full border border-blue-200 bg-blue-50 px-1.5 py-0.5 text-[10px] font-semibold uppercase tracking-wide text-blue-700 dark:border-blue-900 dark:bg-blue-950/50 dark:text-blue-300">
                        Merchant companion
                      </span>
                    )}
                    {agent.kind === "support" && (
                      <span className="inline-flex rounded-full border border-emerald-200 bg-emerald-50 px-1.5 py-0.5 text-[10px] font-semibold uppercase tracking-wide text-emerald-700 dark:border-emerald-900 dark:bg-emerald-950/50 dark:text-emerald-300">
                        Support
                      </span>
                    )}
                  </div>
                  {agent.description ? (
                    <p className="text-sm text-zinc-500">
                      {String(agent.description)}
                    </p>
                  ) : null}
                </div>
                <div className="flex shrink-0 gap-2">
                  <button
                    className="btn-secondary text-xs"
                    onClick={() => {
                      setAssignAgentId(assignAgentId === agent.id ? null : agent.id);
                      setGrantAgentId(null);
                    }}
                  >
                    {assignAgentId === agent.id ? "Cancel" : "Assign customer"}
                  </button>
                  <button
                    className="btn-secondary text-xs"
                    onClick={() => {
                      setGrantAgentId(grantAgentId === agent.id ? null : agent.id);
                      setAssignAgentId(null);
                    }}
                  >
                    {grantAgentId === agent.id ? "Cancel" : "Issue grant"}
                  </button>
                  {(grants[agent.id] ?? []).length === 0 && (
                    <button
                      className="text-xs text-red-600 hover:underline dark:text-red-400"
                      disabled={submitting}
                      onClick={() => onDeleteAgent(agent.id)}
                    >
                      Delete agent
                    </button>
                  )}
                </div>
              </div>

              <table className="table-base">
                <thead>
                  <tr>
                    <th>Merchant</th>
                    <th>Scopes</th>
                    <th>Status</th>
                    <th>Expires</th>
                    <th></th>
                  </tr>
                </thead>
                <tbody>
                  {(grants[agent.id] ?? []).length === 0 ? (
                    <tr>
                      <td colSpan={5} className="text-zinc-500">
                        No grants yet.
                      </td>
                    </tr>
                  ) : (
                    (grants[agent.id] ?? []).map((g) => (
                      <tr key={g.id ?? g.grant_id}>
                        <td>{g.merchant_id}</td>
                        <td className="font-mono text-xs">{g.scopes?.join(", ")}</td>
                        <td>
                          <StatusBadge status={g.status} />
                        </td>
                        <td>{formatDate(g.expires_at)}</td>
                        <td>
                          <div className="flex gap-2">
                            {g.status === "active" && (
                              <button
                                className="text-xs text-red-600 hover:underline dark:text-red-400"
                                disabled={submitting}
                                onClick={() => onRevoke((g.id ?? g.grant_id) as string)}
                              >
                                Revoke
                              </button>
                            )}
                            <button
                              className="text-xs text-zinc-500 hover:underline dark:text-zinc-400"
                              disabled={submitting}
                              onClick={() => onDeleteGrant((g.id ?? g.grant_id) as string)}
                            >
                              Delete
                            </button>
                          </div>
                        </td>
                      </tr>
                    ))
                  )}
                </tbody>
              </table>

              {assignAgentId === agent.id && (
                <form
                  onSubmit={onAssign}
                  className="space-y-3 border-t border-zinc-200 pt-4 dark:border-zinc-800"
                >
                  <p className="text-xs text-zinc-500 dark:text-zinc-400">
                    The customer chats with this agent under their own spending
                    policy, and approves their own purchases.
                  </p>
                  {customers.length === 0 ? (
                    <p className="text-sm text-zinc-500">
                      No customer accounts yet. Any account registered after the
                      first one is a customer.
                    </p>
                  ) : (
                    <div className="flex flex-wrap items-end gap-2">
                      <div className="min-w-56 flex-1">
                        <label className="field-label">Customer</label>
                        <select
                          className="field-input"
                          value={assignUserId}
                          onChange={(e) => setAssignUserId(e.target.value)}
                          required
                        >
                          <option value="">Select a customer…</option>
                          {customers.map((c) => (
                            <option key={c.user_id} value={c.user_id}>
                              {c.display_name ? `${c.display_name} — ${c.email}` : c.email}
                            </option>
                          ))}
                        </select>
                      </div>
                      <button
                        type="submit"
                        disabled={submitting || !assignUserId}
                        className="btn-primary"
                      >
                        {submitting ? "Assigning…" : "Assign"}
                      </button>
                    </div>
                  )}
                </form>
              )}

              {grantAgentId === agent.id && (
                <form onSubmit={onCreateGrant} className="space-y-4 border-t border-zinc-200 pt-4 dark:border-zinc-800">
                  {!selected && (
                    <p className="text-sm text-red-600">Select a merchant in the sidebar first.</p>
                  )}
                  <div>
                    <p className="field-label">Scopes</p>
                    <div className="flex flex-wrap gap-2">
                      {SCOPE_OPTIONS.map((scope) => (
                        <label
                          key={scope}
                          title={SCOPE_WARNINGS[scope]}
                          className={`flex items-center gap-2 rounded-md border px-2 py-1 text-xs ${
                            SCOPE_WARNINGS[scope]
                              ? "border-amber-400 dark:border-amber-700"
                              : "border-zinc-300 dark:border-zinc-700"
                          }`}
                        >
                          <input
                            type="checkbox"
                            checked={scopes.includes(scope)}
                            onChange={() => toggleScope(scope)}
                          />
                          <span className="font-mono">{scope}</span>
                        </label>
                      ))}
                    </div>
                    {scopes
                      .filter((s) => SCOPE_WARNINGS[s])
                      .map((s) => (
                        <p
                          key={s}
                          className="mt-2 rounded-md border border-amber-300 bg-amber-50 px-2.5 py-1.5 text-xs text-amber-900 dark:border-amber-900 dark:bg-amber-950/40 dark:text-amber-200"
                        >
                          <span className="font-mono font-semibold">{s}</span> &mdash;{" "}
                          {SCOPE_WARNINGS[s]}
                        </p>
                      ))}
                  </div>
                  <div className="grid grid-cols-2 gap-4 sm:grid-cols-4">
                    <div>
                      <label className="field-label">Max transaction</label>
                      <input
                        type="number"
                        className="field-input"
                        value={maxTransactionAmount}
                        onChange={(e) => setMaxTransactionAmount(e.target.value)}
                        placeholder="Policy default"
                      />
                    </div>
                    <div>
                      <label className="field-label">Daily limit</label>
                      <input
                        type="number"
                        className="field-input"
                        value={dailySpendLimit}
                        onChange={(e) => setDailySpendLimit(e.target.value)}
                        placeholder="Policy default"
                      />
                    </div>
                    <div>
                      <label className="field-label">Approval threshold</label>
                      <input
                        type="number"
                        className="field-input"
                        value={approvalThreshold}
                        onChange={(e) => setApprovalThreshold(e.target.value)}
                        placeholder="Policy default"
                      />
                    </div>
                    <div>
                      <label className="field-label">Expires at</label>
                      <input
                        type="datetime-local"
                        className="field-input"
                        value={expiresAt}
                        onChange={(e) => setExpiresAt(e.target.value)}
                      />
                    </div>
                  </div>
                  <button type="submit" disabled={submitting || !selected} className="btn-primary">
                    {submitting ? "Issuing..." : "Issue grant"}
                  </button>
                </form>
              )}
            </div>
          ))}
        </div>
      )}
    </div>
  );
}
