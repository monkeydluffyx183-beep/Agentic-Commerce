/**
 * Renders an arbitrary object as a label/value grid. Used for the
 * transaction detail page's User/Agent/Merchant/Checkout/Shopify/Razorpay
 * sections, whose exact field names the API contract doesn't pin down --
 * this renders whatever keys the backend actually returned rather than
 * guessing at named fields and silently dropping the rest.
 */
export function KeyValueSection({
  title,
  data,
}: {
  title: string;
  data: Record<string, unknown> | null | undefined;
}) {
  const entries = data ? Object.entries(data) : [];

  return (
    <div className="card">
      <h3 className="text-sm font-medium text-zinc-500">{title}</h3>
      {entries.length === 0 ? (
        <p className="mt-2 text-sm text-zinc-400">No data</p>
      ) : (
        <dl className="mt-2 space-y-1.5">
          {entries.map(([key, value]) => (
            <div key={key} className="flex items-start justify-between gap-4 text-sm">
              <dt className="text-zinc-500">{key.replace(/_/g, " ")}</dt>
              <dd className="text-right font-medium text-zinc-900 dark:text-zinc-100">
                {renderValue(value)}
              </dd>
            </div>
          ))}
        </dl>
      )}
    </div>
  );
}

function renderValue(value: unknown): string {
  if (value === null || value === undefined) return "—";
  if (typeof value === "object") return JSON.stringify(value);
  return String(value);
}
