/**
 * Razorpay Checkout.js loader + typed wrapper.
 *
 * Why a browser modal at all: Razorpay orders created server-side are only an
 * *intent* — something must actually pay them, and Razorpay offers no
 * server-side "capture this test order" API (verified: `payment.createPaymentJson`
 * 404s on this account). Checkout.js is the real, supported way a customer pays,
 * and it works on localhost, unlike a webhook.
 *
 * The script is loaded lazily on first use rather than in the app shell, so a
 * page that never takes a payment does not pull in a third-party script.
 */

const CHECKOUT_SCRIPT_URL = "https://checkout.razorpay.com/v1/checkout.js";

export interface RazorpaySuccess {
  razorpay_order_id: string;
  razorpay_payment_id: string;
  razorpay_signature: string;
}

/** Values our `complete_checkout` tool returns, which Checkout.js needs. */
export interface RazorpayOpenParams {
  keyId: string;
  orderId: string;
  /** Major units as a decimal string, e.g. "629.95" — display only. */
  amount: string;
  currency: string;
  customerEmail?: string | null;
  customerName?: string | null;
}

interface RazorpayInstance {
  open: () => void;
  on: (event: string, handler: (payload: unknown) => void) => void;
}

declare global {
  interface Window {
    Razorpay?: new (options: Record<string, unknown>) => RazorpayInstance;
  }
}

let loadPromise: Promise<void> | null = null;

export function loadRazorpayCheckout(): Promise<void> {
  if (typeof window === "undefined") {
    return Promise.reject(new Error("Razorpay Checkout can only load in a browser"));
  }
  if (window.Razorpay) return Promise.resolve();
  // Cache the in-flight promise so concurrent clicks share one script tag.
  if (loadPromise) return loadPromise;

  loadPromise = new Promise<void>((resolve, reject) => {
    const existing = document.querySelector<HTMLScriptElement>(
      `script[src="${CHECKOUT_SCRIPT_URL}"]`
    );
    if (existing) {
      existing.addEventListener("load", () => resolve());
      existing.addEventListener("error", () => reject(new Error("Failed to load Razorpay Checkout")));
      return;
    }
    const script = document.createElement("script");
    script.src = CHECKOUT_SCRIPT_URL;
    script.async = true;
    script.onload = () => resolve();
    script.onerror = () => {
      loadPromise = null; // allow a retry after a transient network failure
      reject(new Error("Failed to load Razorpay Checkout — check your connection"));
    };
    document.body.appendChild(script);
  });
  return loadPromise;
}

/**
 * Opens the real Razorpay test-mode payment sheet.
 *
 * Resolves with the success triple, or `null` if the shopper dismissed the
 * modal. Rejects only when the payment itself failed or the script could not
 * load — a dismissal is a normal outcome, not an error.
 *
 * The returned triple is NOT proof of payment on its own: the caller must post
 * it to /api/chat/{agent}/confirm-payment, which HMAC-verifies it server-side
 * and then re-reads the real status from Razorpay.
 */
export async function openRazorpayCheckout(
  params: RazorpayOpenParams
): Promise<RazorpaySuccess | null> {
  await loadRazorpayCheckout();
  const RazorpayCtor = window.Razorpay;
  if (!RazorpayCtor) throw new Error("Razorpay Checkout unavailable");

  return new Promise<RazorpaySuccess | null>((resolve, reject) => {
    let settled = false;
    const settle = (fn: () => void) => {
      if (settled) return;
      settled = true;
      fn();
    };

    const rz = new RazorpayCtor({
      key: params.keyId,
      order_id: params.orderId,
      // Razorpay derives the charged amount from the order itself; these are
      // only what the sheet displays. Amount is in minor units.
      amount: Math.round(Number(params.amount) * 100),
      currency: params.currency,
      name: "Agent Commerce",
      description: `Order ${params.orderId}`,
      prefill: {
        ...(params.customerEmail ? { email: params.customerEmail } : {}),
        ...(params.customerName ? { name: params.customerName } : {}),
      },
      theme: { color: "#18181b" },
      handler: (response: RazorpaySuccess) => settle(() => resolve(response)),
      modal: {
        ondismiss: () => settle(() => resolve(null)),
      },
    });

    rz.on("payment.failed", (payload: unknown) => {
      const err = (payload as { error?: { description?: string; reason?: string } })?.error;
      settle(() =>
        reject(new Error(err?.description || err?.reason || "Payment failed"))
      );
    });

    rz.open();
  });
}
