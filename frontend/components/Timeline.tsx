import { AuditEvent } from "@/lib/types";
import { auditActionLabel } from "@/lib/audit-labels";
import { formatDate } from "@/lib/format";

const RESULT_DOT: Record<string, string> = {
  success: "bg-green-500",
  failure: "bg-red-500",
  denied: "bg-red-500",
};

/**
 * Vertical timeline rendered strictly from the real
 * GET /api/transactions/{checkout_id} response's `timeline` array (ordered
 * AuditEvents). No synthetic steps are added -- if the backend hasn't
 * recorded a step yet, it simply doesn't appear here.
 */
export function Timeline({ events }: { events: AuditEvent[] }) {
  if (events.length === 0) {
    return <p className="text-sm text-zinc-500">No audit events recorded yet.</p>;
  }

  return (
    <ol className="relative border-l border-zinc-200 dark:border-zinc-800">
      {events.map((event, idx) => {
        const dot = RESULT_DOT[event.result ?? ""] ?? "bg-zinc-400";
        return (
          <li key={event.id ?? idx} className="mb-6 ml-4">
            <span
              className={`absolute -left-1.5 mt-1.5 h-3 w-3 rounded-full border border-white dark:border-zinc-950 ${dot}`}
            />
            <div className="flex flex-wrap items-baseline justify-between gap-x-3">
              <p className="text-sm font-medium text-zinc-900 dark:text-zinc-100">
                {auditActionLabel(event.action)}
              </p>
              <time className="text-xs text-zinc-500">{formatDate(event.timestamp)}</time>
            </div>
            <div className="mt-1 flex flex-wrap gap-x-3 text-xs text-zinc-500">
              {event.result && <span>result: {event.result}</span>}
              {event.policy_decision && <span>policy: {event.policy_decision}</span>}
              {event.failure_reason && (
                <span className="text-red-600 dark:text-red-400">
                  {event.failure_reason}
                </span>
              )}
              {event.razorpay_order_id && <span>razorpay order: {event.razorpay_order_id}</span>}
              {event.razorpay_payment_id && <span>razorpay payment: {event.razorpay_payment_id}</span>}
              {event.shopify_resource_id && <span>shopify: {event.shopify_resource_id}</span>}
            </div>
          </li>
        );
      })}
    </ol>
  );
}
