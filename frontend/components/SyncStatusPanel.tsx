import { ShopifySyncStatus } from "@/lib/types";
import { StatusBadge } from "./StatusBadge";
import { formatDate } from "@/lib/format";

/**
 * The contract (docs/API_CONTRACT.md) only promises "counts + webhook_status
 * + sync_errors + stale_resources" for GET .../shopify/status -- it doesn't
 * pin down exact key names for the counts. This reads several plausible
 * key spellings so it renders real backend numbers under whichever name the
 * implementation lands on, but it NEVER invents a number that isn't present
 * under any of them (falls back to "—", not a fabricated placeholder).
 */
function pickNumber(
  status: ShopifySyncStatus,
  keys: string[]
): number | null {
  for (const key of keys) {
    const value = status[key];
    if (typeof value === "number") return value;
  }
  return null;
}

function Metric({
  label,
  value,
  ok,
}: {
  label: string;
  value: string;
  ok: boolean | null;
}) {
  return (
    <div className="flex items-center justify-between border-b border-zinc-100 py-2 last:border-0 dark:border-zinc-800">
      <span className="text-sm text-zinc-600 dark:text-zinc-400">{label}</span>
      <span className="flex items-center gap-2 text-sm font-medium text-zinc-900 dark:text-zinc-100">
        {ok === true && <span className="text-green-600 dark:text-green-400">✓</span>}
        {ok === false && <span className="text-red-600 dark:text-red-400">✗</span>}
        {value}
      </span>
    </div>
  );
}

export function SyncStatusPanel({
  status,
  connected,
}: {
  status: ShopifySyncStatus | null;
  connected: boolean;
}) {
  const products = status ? pickNumber(status, ["products_synced", "products_count", "product_count"]) : null;
  const variants = status ? pickNumber(status, ["variants_synced", "variants_count", "variant_count"]) : null;
  const inventorySynced = status?.["inventory_synced"];
  const ordersSynced = status?.["orders_synced"];
  const customersSynced = status?.["customers_synced"];

  const webhookStatus = status?.webhook_status;
  const syncErrors = status?.sync_errors;
  const staleResources = status?.stale_resources;

  const syncErrorsList = Array.isArray(syncErrors) ? syncErrors : null;
  const staleList = Array.isArray(staleResources) ? staleResources : null;

  return (
    <div className="card space-y-1">
      <Metric label="Shopify" value={connected ? "Connected" : "Not connected"} ok={connected} />
      <Metric
        label="Products"
        value={products === null ? "—" : products.toLocaleString()}
        ok={products === null ? null : true}
      />
      {variants !== null && (
        <Metric label="Variants" value={variants.toLocaleString()} ok={true} />
      )}
      <Metric
        label="Inventory"
        value={
          typeof inventorySynced === "boolean"
            ? inventorySynced ? "Synced" : "Not synced"
            : inventorySynced !== undefined
              ? String(inventorySynced)
              : "—"
        }
        ok={typeof inventorySynced === "boolean" ? inventorySynced : null}
      />
      <Metric
        label="Orders"
        value={
          typeof ordersSynced === "boolean"
            ? ordersSynced ? "Synced" : "Not synced"
            : ordersSynced !== undefined
              ? String(ordersSynced)
              : "—"
        }
        ok={typeof ordersSynced === "boolean" ? ordersSynced : null}
      />
      {customersSynced !== undefined && (
        <Metric
          label="Customers"
          value={
            typeof customersSynced === "boolean"
              ? customersSynced ? "Synced" : "Not synced"
              : String(customersSynced)
          }
          ok={typeof customersSynced === "boolean" ? customersSynced : null}
        />
      )}

      <div className="pt-3">
        <div className="flex items-center justify-between py-1">
          <span className="text-sm text-zinc-600 dark:text-zinc-400">Webhook status</span>
          {typeof webhookStatus === "string" ? (
            <StatusBadge status={webhookStatus} />
          ) : (
            <span className="text-sm text-zinc-900 dark:text-zinc-100">
              {webhookStatus !== undefined ? JSON.stringify(webhookStatus) : "—"}
            </span>
          )}
        </div>
        <div className="flex items-center justify-between py-1">
          <span className="text-sm text-zinc-600 dark:text-zinc-400">Last synced</span>
          <span className="text-sm text-zinc-900 dark:text-zinc-100">
            {formatDate(status?.last_synced_at as string | undefined)}
          </span>
        </div>
      </div>

      {syncErrorsList && syncErrorsList.length > 0 && (
        <div className="mt-3 rounded-md border border-red-200 bg-red-50 p-3 dark:border-red-900 dark:bg-red-950">
          <p className="text-xs font-medium text-red-800 dark:text-red-300">Sync errors</p>
          <ul className="mt-1 list-inside list-disc text-xs text-red-700 dark:text-red-400">
            {syncErrorsList.map((err, i) => (
              <li key={i}>{typeof err === "string" ? err : JSON.stringify(err)}</li>
            ))}
          </ul>
        </div>
      )}

      {staleList && staleList.length > 0 && (
        <div className="mt-3 rounded-md border border-yellow-200 bg-yellow-50 p-3 dark:border-yellow-900 dark:bg-yellow-950">
          <p className="text-xs font-medium text-yellow-800 dark:text-yellow-300">Stale resources</p>
          <ul className="mt-1 list-inside list-disc text-xs text-yellow-700 dark:text-yellow-400">
            {staleList.map((res, i) => (
              <li key={i}>{typeof res === "string" ? res : JSON.stringify(res)}</li>
            ))}
          </ul>
        </div>
      )}
    </div>
  );
}
