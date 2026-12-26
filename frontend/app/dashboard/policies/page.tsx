"use client";

import { FormEvent, useEffect, useState } from "react";
import { api, ApiError } from "@/lib/api";
import { ErrorBanner, SuccessBanner } from "@/components/ErrorBanner";
import { StatusBadge } from "@/components/StatusBadge";
import { formatDate, formatMoney } from "@/lib/format";
import { Policy } from "@/lib/types";

const CATEGORY_OPTIONS = ["electronics", "clothing", "books", "home", "beauty", "sports"];

export default function PoliciesPage() {
  const [active, setActive] = useState<Policy | null>(null);
  const [history, setHistory] = useState<Policy[]>([]);
  const [error, setError] = useState<string | null>(null);
  const [success, setSuccess] = useState<string | null>(null);
  const [loading, setLoading] = useState(true);
  const [submitting, setSubmitting] = useState(false);
  const [editing, setEditing] = useState(false);

  const [maxTransactionAmount, setMaxTransactionAmount] = useState("5000");
  const [dailySpendLimit, setDailySpendLimit] = useState("15000");
  const [approvalThreshold, setApprovalThreshold] = useState("2000");
  const [allowedCategories, setAllowedCategories] = useState<string[]>([]);
  const [blockedCategories, setBlockedCategories] = useState<string[]>([]);
  const [requireApprovalForNewMerchant, setRequireApprovalForNewMerchant] =
    useState(false);

  async function load() {
    setLoading(true);
    setError(null);
    try {
      const [activePolicy, historyList] = await Promise.all([
        api.get<Policy>("/api/policies/active").catch((err) => {
          if (err instanceof ApiError && err.status === 404) return null;
          throw err;
        }),
        api.get<Policy[]>("/api/policies/history").catch(() => []),
      ]);
      setActive(activePolicy);
      setHistory(historyList);
      if (activePolicy) {
        setMaxTransactionAmount(String(activePolicy.max_transaction_amount));
        setDailySpendLimit(String(activePolicy.daily_spend_limit));
        setApprovalThreshold(String(activePolicy.approval_threshold));
        setAllowedCategories(activePolicy.allowed_categories ?? []);
        setBlockedCategories(activePolicy.blocked_categories ?? []);
        setRequireApprovalForNewMerchant(
          !!activePolicy.require_approval_for_new_merchant
        );
      }
    } catch (err) {
      setError(err instanceof ApiError ? err.message : "Failed to load policy");
    } finally {
      setLoading(false);
    }
  }

  useEffect(() => {
    load();
  }, []);

  function toggleCategory(list: string[], setList: (v: string[]) => void, category: string) {
    setList(list.includes(category) ? list.filter((c) => c !== category) : [...list, category]);
  }

  async function onSave(e: FormEvent) {
    e.preventDefault();
    setSubmitting(true);
    setError(null);
    setSuccess(null);
    const body = {
      max_transaction_amount: Number(maxTransactionAmount),
      daily_spend_limit: Number(dailySpendLimit),
      approval_threshold: Number(approvalThreshold),
      allowed_categories: allowedCategories,
      blocked_categories: blockedCategories,
      require_approval_for_new_merchant: requireApprovalForNewMerchant,
    };
    try {
      if (active) {
        await api.put<Policy>("/api/policies", body);
        setSuccess("New policy version created.");
      } else {
        await api.post<Policy>("/api/policies", body);
        setSuccess("Policy created.");
      }
      setEditing(false);
      await load();
    } catch (err) {
      setError(err instanceof ApiError ? err.message : "Failed to save policy");
    } finally {
      setSubmitting(false);
    }
  }

  if (loading) {
    return <p className="text-sm text-zinc-500">Loading policy...</p>;
  }

  return (
    <div className="max-w-3xl space-y-6">
      <div>
        <h1 className="text-2xl font-semibold text-zinc-900 dark:text-zinc-50">
          Policies
        </h1>
        <p className="mt-1 text-sm text-zinc-500">
          Policies are versioned — changing a value creates a new version;
          existing approvals keep the version active when they were created.
        </p>
      </div>

      <ErrorBanner message={error} />
      <SuccessBanner message={success} />

      {!editing ? (
        <div className="card space-y-4">
          <div className="flex items-center justify-between">
            <h2 className="text-lg font-medium">Active policy</h2>
            <button className="btn-secondary" onClick={() => setEditing(true)}>
              {active ? "Edit (creates new version)" : "Create policy"}
            </button>
          </div>
          {!active ? (
            <p className="text-sm text-zinc-500">No policy configured yet.</p>
          ) : (
            <dl className="grid grid-cols-2 gap-4 text-sm sm:grid-cols-3">
              <div>
                <dt className="text-zinc-500">Version</dt>
                <dd>{active.version ?? active.policy_version ?? "—"}</dd>
              </div>
              <div>
                <dt className="text-zinc-500">Max transaction</dt>
                <dd>{formatMoney(active.max_transaction_amount, "INR")}</dd>
              </div>
              <div>
                <dt className="text-zinc-500">Daily spend limit</dt>
                <dd>{formatMoney(active.daily_spend_limit, "INR")}</dd>
              </div>
              <div>
                <dt className="text-zinc-500">Approval threshold</dt>
                <dd>{formatMoney(active.approval_threshold, "INR")}</dd>
              </div>
              <div>
                <dt className="text-zinc-500">Allowed categories</dt>
                <dd>{active.allowed_categories?.join(", ") || "—"}</dd>
              </div>
              <div>
                <dt className="text-zinc-500">Blocked categories</dt>
                <dd>{active.blocked_categories?.join(", ") || "—"}</dd>
              </div>
              <div>
                <dt className="text-zinc-500">Approval for new merchants</dt>
                <dd>{active.require_approval_for_new_merchant ? "Required" : "Not required"}</dd>
              </div>
            </dl>
          )}
        </div>
      ) : (
        <form onSubmit={onSave} className="card space-y-4">
          <h2 className="text-lg font-medium">
            {active ? "Edit policy (creates a new version)" : "Create policy"}
          </h2>
          <div className="grid grid-cols-1 gap-4 sm:grid-cols-3">
            <div>
              <label className="field-label">Max transaction amount</label>
              <input
                type="number"
                min={0}
                required
                className="field-input"
                value={maxTransactionAmount}
                onChange={(e) => setMaxTransactionAmount(e.target.value)}
              />
            </div>
            <div>
              <label className="field-label">Daily spend limit</label>
              <input
                type="number"
                min={0}
                required
                className="field-input"
                value={dailySpendLimit}
                onChange={(e) => setDailySpendLimit(e.target.value)}
              />
            </div>
            <div>
              <label className="field-label">Approval threshold</label>
              <input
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
                <label key={cat} className="flex items-center gap-2 rounded-md border border-zinc-300 px-3 py-1.5 text-sm dark:border-zinc-700">
                  <input
                    type="checkbox"
                    checked={allowedCategories.includes(cat)}
                    onChange={() => toggleCategory(allowedCategories, setAllowedCategories, cat)}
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
                <label key={cat} className="flex items-center gap-2 rounded-md border border-zinc-300 px-3 py-1.5 text-sm dark:border-zinc-700">
                  <input
                    type="checkbox"
                    checked={blockedCategories.includes(cat)}
                    onChange={() => toggleCategory(blockedCategories, setBlockedCategories, cat)}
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

          <div className="flex gap-3">
            <button type="submit" disabled={submitting} className="btn-primary">
              {submitting ? "Saving..." : "Save"}
            </button>
            <button type="button" className="btn-secondary" onClick={() => setEditing(false)}>
              Cancel
            </button>
          </div>
        </form>
      )}

      <div className="card">
        <h2 className="text-lg font-medium">Version history</h2>
        <table className="table-base mt-3">
          <thead>
            <tr>
              <th>Version</th>
              <th>Max tx</th>
              <th>Daily limit</th>
              <th>Approval threshold</th>
              <th>Active</th>
              <th>Created</th>
            </tr>
          </thead>
          <tbody>
            {history.length === 0 ? (
              <tr>
                <td colSpan={6} className="text-zinc-500">
                  No policy versions yet.
                </td>
              </tr>
            ) : (
              history.map((p) => (
                <tr key={String(p.id ?? p.version ?? p.policy_version)}>
                  <td>{p.version ?? p.policy_version}</td>
                  <td>{formatMoney(p.max_transaction_amount, "INR")}</td>
                  <td>{formatMoney(p.daily_spend_limit, "INR")}</td>
                  <td>{formatMoney(p.approval_threshold, "INR")}</td>
                  <td>
                    <StatusBadge status={p.is_active ? "active" : "inactive"} />
                  </td>
                  <td>{formatDate(p.created_at)}</td>
                </tr>
              ))
            )}
          </tbody>
        </table>
      </div>
    </div>
  );
}
