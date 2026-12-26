"use client";

import { useCallback, useEffect, useState } from "react";
import { useParams, useRouter } from "next/navigation";
import { api, ApiError } from "@/lib/api";
import { ErrorBanner, SuccessBanner } from "@/components/ErrorBanner";
import { StatusBadge } from "@/components/StatusBadge";
import { formatMoney } from "@/lib/format";
import { openRazorpayCheckout } from "@/lib/razorpay";
import { useAuth } from "@/lib/auth-context";
import { Approval } from "@/lib/types";

/**
 * Matches prompt.md §42 exactly: Merchant / Product / Quantity / Total /
 * Currency / "User policy: Max purchase ₹X" / "Approval reason: <explanation>"
 * / Payment: Razorpay / [Approve] [Reject]. Every value below is read
 * directly from GET /api/approvals/{id} -- nothing here is invented client
 * side, including the approval reason text (policy/evaluator.py:explain).
 */
export default function ApprovalDetailPage() {
  const params = useParams<{ id: string }>();
  const router = useRouter();
  const [approval, setApproval] = useState<Approval | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [success, setSuccess] = useState<string | null>(null);
  const [loading, setLoading] = useState(true);
  const [deciding, setDeciding] = useState(false);
  const [paying, setPaying] = useState(false);
  const [paymentStatus, setPaymentStatus] = useState<string | null>(null);
  const { user } = useAuth();

  async function load() {
    setLoading(true);
    setError(null);
    try {
      const detail = await api.get<Approval>(`/api/approvals/${params.id}`);
      setApproval(detail);
    } catch (err) {
      setError(err instanceof ApiError ? err.message : "Failed to load approval");
    } finally {
      setLoading(false);
    }
  }

  useEffect(() => {
    load();
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [params.id]);

  /**
   * Take payment for an already-approved checkout, from this page.
   *
   * Approving only unblocks payment -- it never charges anything. Previously
   * the pay step existed solely in the chat, so approving here left you on a
   * page with nothing further to do and no route to Razorpay. Same three
   * steps the chat uses, and deliberately the same endpoints: the amount is
   * created server-side by complete_checkout, the browser only collects the
   * card, and confirm-payment re-reads the true status from Razorpay rather
   * than trusting the browser's claim of success.
   */
  const payNow = useCallback(
    async (agentId: string, checkoutId: string) => {
      setPaying(true);
      setError(null);
      setSuccess(null);
      setPaymentStatus("Creating Razorpay order…");
      try {
        const res = await api.post<{ result: Record<string, unknown> }>(
          `/api/chat/${agentId}/action`,
          { tool: "complete_checkout", arguments: { checkout_id: checkoutId } }
        );
        const r = res.result ?? {};
        const orderId = r.razorpay_order_id as string | undefined;
        const keyId = r.razorpay_key_id as string | undefined;
        if (!orderId || !keyId) {
          throw new Error("Razorpay order was not created — is Razorpay configured?");
        }

        setPaymentStatus("Opening Razorpay checkout…");
        const success = await openRazorpayCheckout({
          keyId,
          orderId,
          amount: String(r.amount ?? approval?.amount ?? "0"),
          currency: String(r.currency ?? approval?.currency ?? "INR"),
          customerEmail: user?.email,
          customerName: user?.display_name ?? null,
        });

        if (!success) {
          setPaymentStatus(null);
          setError("Payment cancelled — this purchase is still awaiting payment.");
          return;
        }

        setPaymentStatus("Verifying payment with Razorpay…");
        const confirmed = await api.post<{
          payment: { status: string; failure_reason?: string | null };
        }>(`/api/chat/${agentId}/confirm-payment`, {
          checkout_id: checkoutId,
          ...success,
        });

        setPaymentStatus(null);
        if (confirmed.payment.status === "CAPTURED") {
          setSuccess("Payment captured. Your order is confirmed.");
        } else {
          setError(
            `Payment status is ${confirmed.payment.status.toLowerCase()}.${
              confirmed.payment.failure_reason ? ` ${confirmed.payment.failure_reason}` : ""
            }`
          );
        }
        await load();
      } catch (err) {
        setPaymentStatus(null);
        setError(
          err instanceof ApiError
            ? err.message
            : (err as Error)?.message ?? "Payment failed"
        );
      } finally {
        setPaying(false);
      }
    },
    // eslint-disable-next-line react-hooks/exhaustive-deps
    [approval?.amount, approval?.currency, user]
  );

  async function onDecide(approve: boolean) {
    setDeciding(true);
    setError(null);
    setSuccess(null);
    try {
      await api.post(`/api/approvals/${params.id}/decide`, { approve });
      const detail = await api.get<Approval>(`/api/approvals/${params.id}`);
      setApproval(detail);

      // Approving is only half the job -- it unblocks payment, it does not
      // charge. Go straight into the Razorpay sheet so approving leads
      // somewhere instead of dead-ending on this page.
      const agentId = detail.agent_id as string | undefined;
      const checkoutId = detail.checkout_id as string | undefined;
      if (approve && agentId && checkoutId) {
        await payNow(agentId, checkoutId);
      } else if (approve) {
        setSuccess("Purchase approved — open the chat to complete payment.");
      } else {
        setSuccess("Purchase rejected.");
      }
    } catch (err) {
      if (err instanceof ApiError) {
        // The 409 "approval invalidated" case renders the backend's exact
        // message text (prompt.md §30) -- never constructed client-side.
        setError(err.message);
      } else {
        setError("Failed to record decision");
      }
    } finally {
      setDeciding(false);
    }
  }

  if (loading) {
    return <p className="text-sm text-zinc-500">Loading approval...</p>;
  }

  if (!approval) {
    return <ErrorBanner message={error ?? "Approval not found"} />;
  }

  const productName =
    approval.product_name ??
    approval.line_items?.[0]?.product_name ??
    approval.line_items?.[0]?.title ??
    "—";
  const quantity = approval.quantity ?? approval.line_items?.[0]?.quantity ?? 1;
  const total = approval.total_amount ?? approval.amount;
  const maxPurchase = (approval.max_transaction_amount ??
    approval.policy_limits?.max_transaction_amount) as number | string | undefined;
  const decided = approval.status !== "pending";
  // Approved, but the checkout has not been paid yet. checkout_status comes
  // straight from the Checkout row (GET /api/approvals/{id}), so this is the
  // real state, not an inference from the approval alone.
  const awaitingPayment =
    approval.status === "approved" &&
    approval.checkout_status === "APPROVED" &&
    Boolean(approval.agent_id) &&
    Boolean(approval.checkout_id);

  return (
    <div className="mx-auto max-w-xl space-y-6">
      <button
        onClick={() => router.push("/dashboard/approvals")}
        className="text-sm text-zinc-500 hover:underline"
      >
        ← Back to approvals
      </button>

      <div className="card space-y-5">
        <div className="flex items-center justify-between">
          <h1 className="text-xl font-semibold text-zinc-900 dark:text-zinc-50">
            Purchase approval
          </h1>
          <StatusBadge status={approval.status} />
        </div>

        <ErrorBanner message={error} />
        <SuccessBanner message={success} />

        <dl className="space-y-3 text-sm">
          <Row label="Merchant" value={approval.merchant_name ?? approval.merchant_id ?? "—"} />
          <Row label="Product" value={String(productName)} />
          <Row label="Quantity" value={String(quantity)} />
          <Row label="Total" value={formatMoney(total, approval.currency)} />
          <Row label="Currency" value={approval.currency ?? "—"} />
          <Row
            label="User policy"
            value={
              maxPurchase !== undefined && maxPurchase !== null
                ? `Max purchase ${formatMoney(maxPurchase, approval.currency)}`
                : "—"
            }
          />
          <Row
            label="Approval reason"
            value={
              approval.explanation ??
              (approval.reason_codes && approval.reason_codes.length > 0
                ? approval.reason_codes.join(", ")
                : "—")
            }
          />
          <Row label="Payment" value="Razorpay" />
        </dl>

        {paymentStatus && (
          <p className="text-sm text-amber-700 dark:text-amber-400">{paymentStatus}</p>
        )}

        {!decided ? (
          <div className="space-y-2 pt-2">
            <div className="flex gap-3">
              <button
                onClick={() => onDecide(true)}
                disabled={deciding || paying}
                className="btn-primary flex-1 bg-green-600 hover:bg-green-500"
              >
                {deciding || paying ? "Submitting..." : "Approve & pay"}
              </button>
              <button
                onClick={() => onDecide(false)}
                disabled={deciding || paying}
                className="btn-danger flex-1"
              >
                {deciding ? "Submitting..." : "Reject"}
              </button>
            </div>
            <p className="text-xs text-zinc-500">
              Approving opens Razorpay to complete this payment. Nothing is charged
              until you finish the payment sheet.
            </p>
          </div>
        ) : awaitingPayment ? (
          // Approved earlier but never paid -- without this, the purchase is
          // stranded here with no route to Razorpay.
          <div className="space-y-2 pt-2">
            <button
              onClick={() => payNow(approval.agent_id as string, approval.checkout_id as string)}
              disabled={paying}
              className="btn-primary w-full"
            >
              {paying ? "Opening Razorpay…" : "Pay with Razorpay"}
            </button>
            <p className="text-xs text-zinc-500">
              Approved — this purchase still needs payment to complete.
            </p>
          </div>
        ) : (
          <p className="text-sm text-zinc-500">
            This approval has already been decided.
          </p>
        )}
      </div>
    </div>
  );
}

function Row({ label, value }: { label: string; value: string }) {
  return (
    <div className="flex items-center justify-between border-b border-zinc-100 pb-2 dark:border-zinc-800">
      <dt className="text-zinc-500">{label}</dt>
      <dd className="font-medium text-zinc-900 dark:text-zinc-100">{value}</dd>
    </div>
  );
}
