"use client";

import Link from "next/link";
import { formatPrice } from "./ProductCard";

/**
 * Cart and checkout summaries rendered from real tool output.
 *
 * The checkout total shown here is the *trusted* amount computed by the backend
 * from the Shopify draft order — never a client-side sum of line items, and
 * never a figure the LLM produced (prompt.md §26/§54). `next_step` likewise
 * comes from the policy engine's decision, so the button we offer is the one
 * the backend will actually permit.
 */

export interface CheckoutData {
  checkout_id: string;
  status?: string;
  currency?: string;
  subtotal_amount?: string;
  tax_amount?: string;
  shipping_amount?: string;
  total_amount?: string;
  next_step?: string | null;
  /** Set only when an Approval row exists and is PENDING. Distinguishes
   *  "policy wants approval, none requested yet" from "requested, a human
   *  must decide" -- checkout.status is AWAITING_APPROVAL in both. */
  pending_approval_id?: string | null;
  line_items?: Array<Record<string, unknown>>;
  decision_record?: {
    decision?: string;
    explanation?: string;
    reason_codes?: string[];
  };
}

export interface CartData {
  cart_id: string;
  status?: string;
  items?: Array<{ variant_id: string; quantity: number }>;
}

export function CartSummary({
  cart,
  onCreateCheckout,
  busy,
}: {
  cart: CartData;
  onCreateCheckout?: (cartId: string) => void;
  busy?: boolean;
}) {
  const count = (cart.items ?? []).reduce((n, i) => n + (i.quantity ?? 0), 0);
  return (
    <div className="flex items-center justify-between gap-3">
      <div>
        <p className="chat-meta">Cart</p>
        <p className="mt-0.5 text-sm font-medium text-zinc-900 dark:text-zinc-100">
          {count} {count === 1 ? "item" : "items"}
        </p>
      </div>
      {onCreateCheckout && count > 0 && (
        <button
          onClick={() => onCreateCheckout(cart.cart_id)}
          disabled={busy}
          className="btn-primary shrink-0 px-3 py-1.5 text-xs"
        >
          Create checkout
        </button>
      )}
    </div>
  );
}

export function CheckoutSummary({
  checkout,
  onRequestApproval,
  onCompleteCheckout,
  onRefresh,
  busy,
}: {
  checkout: CheckoutData;
  onRequestApproval?: (checkoutId: string) => void;
  onCompleteCheckout?: (checkoutId: string) => void;
  /** Re-read this checkout so the card reflects a decision made elsewhere
   *  (the Approvals page is a different screen; without this the card would
   *  keep offering "Request approval" after you had already approved). */
  onRefresh?: (checkoutId: string) => void;
  busy?: boolean;
}) {
  const decision = checkout.decision_record?.decision;
  const next = checkout.next_step;
  // Status alone is ambiguous here, and getting this wrong stranded the flow:
  // create_checkout moves a checkout to AWAITING_APPROVAL as soon as policy
  // says REQUIRES_APPROVAL -- which is BEFORE request_purchase_approval has
  // created the Approval row. Keying "waiting for a human" off the status
  // hid the very button that creates the approval, so the card pointed at an
  // Approvals page that had nothing in it. `pending_approval_id` is what
  // actually distinguishes the two states.
  const hasPendingApproval = Boolean(checkout.pending_approval_id);
  const needsApprovalRequest =
    next === "request_purchase_approval" && !hasPendingApproval;
  const currency = checkout.currency;

  const tone =
    decision === "DENY"
      ? "border-red-200 dark:border-red-900/60"
      : decision === "REQUIRES_APPROVAL"
        ? "border-amber-200 dark:border-amber-900/60"
        : "border-zinc-200 dark:border-zinc-800";

  return (
    <div className={`overflow-hidden rounded-lg border ${tone}`}>
      <div className="border-b border-inherit px-4 py-3">
        <div className="flex items-start justify-between gap-4">
          <div>
            <p className="chat-meta">Checkout</p>
            <p className="tabular mt-1 text-xl font-semibold tracking-tight text-zinc-900 dark:text-zinc-50">
              {formatPrice(checkout.total_amount, currency)}
            </p>
          </div>
          {checkout.status && (
            <span className="shrink-0 rounded-full border border-zinc-200 px-2 py-0.5 text-[10px] font-semibold uppercase tracking-wide text-zinc-500 dark:border-zinc-700 dark:text-zinc-400">
              {checkout.status.replace(/_/g, " ")}
            </span>
          )}
        </div>

        <dl className="mt-3 space-y-1 text-xs text-zinc-500 dark:text-zinc-400">
          <Line label="Subtotal" value={formatPrice(checkout.subtotal_amount, currency)} />
          {checkout.tax_amount && Number(checkout.tax_amount) > 0 && (
            <Line label="Tax" value={formatPrice(checkout.tax_amount, currency)} />
          )}
          {checkout.shipping_amount && Number(checkout.shipping_amount) > 0 && (
            <Line label="Shipping" value={formatPrice(checkout.shipping_amount, currency)} />
          )}
        </dl>
      </div>

      {/* The policy engine's own explanation, rendered verbatim. */}
      {checkout.decision_record?.explanation && (
        <div
          className={
            decision === "DENY"
              ? "bg-red-50/70 px-4 py-2.5 dark:bg-red-950/30"
              : decision === "REQUIRES_APPROVAL"
                ? "bg-amber-50/70 px-4 py-2.5 dark:bg-amber-950/30"
                : "bg-green-50/60 px-4 py-2.5 dark:bg-green-950/20"
          }
        >
          <p
            className={
              decision === "DENY"
                ? "text-xs leading-relaxed text-red-800 dark:text-red-300"
                : decision === "REQUIRES_APPROVAL"
                  ? "text-xs leading-relaxed text-amber-800 dark:text-amber-300"
                  : "text-xs leading-relaxed text-green-800 dark:text-green-300"
            }
          >
            {checkout.decision_record.explanation}
          </p>
        </div>
      )}

      <div className="flex flex-wrap items-center gap-2 px-4 py-3">
        {needsApprovalRequest && onRequestApproval && (
          <button
            onClick={() => onRequestApproval(checkout.checkout_id)}
            disabled={busy}
            className="btn-primary px-3 py-1.5 text-xs"
          >
            Request approval
          </button>
        )}
        {/* Awaiting a decision made on the Approvals page. The card polls
            itself, so this normally flips to "Pay with Razorpay" on its own;
            the button is the manual path if a poll was missed. */}
        {hasPendingApproval && (
          <>
            <Link href="/dashboard/approvals" className="btn-primary px-3 py-1.5 text-xs">
              Review &amp; approve
            </Link>
            {onRefresh && (
              <button
                onClick={() => onRefresh(checkout.checkout_id)}
                disabled={busy}
                className="btn-secondary px-3 py-1.5 text-xs"
              >
                I&rsquo;ve approved &mdash; check now
              </button>
            )}
            <span className="text-[11px] text-amber-700 dark:text-amber-400">
              Waiting for your approval&hellip;
            </span>
          </>
        )}
        {next === "complete_checkout" && onCompleteCheckout && (
          <button
            onClick={() => onCompleteCheckout(checkout.checkout_id)}
            disabled={busy}
            className="btn-primary px-3 py-1.5 text-xs"
          >
            Pay with Razorpay
          </button>
        )}
        {next === null && decision === "DENY" && (
          <p className="text-xs text-red-700 dark:text-red-400">
            Blocked by your policy — no payment is possible.
          </p>
        )}
        <Link
          href={`/dashboard/transactions/${checkout.checkout_id}`}
          className="ml-auto text-[11px] font-medium text-zinc-500 hover:text-zinc-900 dark:text-zinc-400 dark:hover:text-zinc-100"
        >
          Full timeline →
        </Link>
      </div>
    </div>
  );
}

export function PaymentSummary({ payment }: { payment: Record<string, unknown> }) {
  const status = String(payment.status ?? "");
  const razorpayOrderId = payment.razorpay_order_id as string | undefined;
  return (
    <div>
      <p className="chat-meta">Razorpay payment</p>
      <p className="mt-1 text-sm font-medium text-zinc-900 dark:text-zinc-100">
        {status.replace(/_/g, " ") || "created"}
      </p>
      {razorpayOrderId && (
        <p className="mt-1 font-mono text-[11px] text-zinc-500 dark:text-zinc-400">
          {razorpayOrderId}
        </p>
      )}
      <p className="mt-2 text-[11px] leading-relaxed text-zinc-500 dark:text-zinc-400">
        Test mode. Payment is confirmed only by a verified Razorpay webhook — this
        panel reflects stored state, never an assumed outcome.
      </p>
    </div>
  );
}

function Line({ label, value }: { label: string; value: string }) {
  return (
    <div className="flex justify-between gap-4">
      <dt>{label}</dt>
      <dd className="tabular text-zinc-700 dark:text-zinc-300">{value}</dd>
    </div>
  );
}
