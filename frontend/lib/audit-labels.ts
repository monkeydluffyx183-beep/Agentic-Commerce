// Maps the canonical AuditEvent.action constants
// (sdk/agent_commerce/audit/events.py) to human-readable timeline labels
// (prompt.md §44: Request -> Agent decision -> Product -> Cart -> Checkout ->
// Policy -> Approval -> Razorpay -> Payment -> Webhook -> Final state).
// Only actions that actually appear in the real timeline array are rendered
// -- this map never fabricates a step that isn't present in the backend
// response, it just makes known action names readable.
export const AUDIT_ACTION_LABELS: Record<string, string> = {
  USER_REQUEST: "Request",
  TOOL_SEARCH_CATALOG: "Agent searched catalog",
  TOOL_GET_PRODUCT: "Agent inspected product",
  TOOL_CREATE_CART: "Agent created cart",
  TOOL_ADD_TO_CART: "Agent added item to cart",
  TOOL_REMOVE_FROM_CART: "Agent removed item from cart",
  TOOL_UPDATE_CART: "Agent updated cart",
  TOOL_CREATE_CHECKOUT: "Agent created checkout",
  TOOL_REQUEST_PURCHASE_APPROVAL: "Agent requested purchase approval",
  TOOL_COMPLETE_CHECKOUT: "Agent completed checkout",
  TOOL_GET_ORDER: "Agent checked order",
  TOOL_GET_PAYMENT_STATUS: "Agent checked payment status",

  SHOPIFY_QUERY: "Shopify queried",
  PRODUCT_SELECTED: "Product selected",
  CART_CREATED: "Cart created",
  CART_UPDATED: "Cart updated",
  CHECKOUT_CREATED: "Checkout created",
  POLICY_EVALUATED: "Policy evaluated",
  APPROVAL_REQUESTED: "Approval requested",
  USER_APPROVED: "User approved",
  USER_REJECTED: "User rejected",
  APPROVAL_INVALIDATED: "Approval invalidated (checkout changed)",
  RAZORPAY_ORDER_CREATED: "Razorpay order created",
  PAYMENT_PENDING: "Payment pending",
  PAYMENT_CAPTURED: "Payment captured",
  PAYMENT_FAILED: "Payment failed",
  RAZORPAY_WEBHOOK_RECEIVED: "Razorpay webhook received",
  SHOPIFY_WEBHOOK_RECEIVED: "Shopify webhook received",
  PAYMENT_RECONCILED: "Payment reconciled",
  ORDER_CONFIRMED: "Order confirmed (final state)",
  ORDER_PAYMENT_FAILED: "Order payment failed (final state)",
  INVENTORY_RESERVATION_RELEASED: "Inventory reservation released",

  SECURITY_CROSS_USER_DENIED: "Denied: cross-user access blocked",
  SECURITY_SCOPE_DENIED: "Denied: missing scope",
  SECURITY_TOOL_NOT_ALLOWED: "Denied: tool not allowed",
};

export function auditActionLabel(action: string): string {
  return AUDIT_ACTION_LABELS[action] ?? action.replace(/_/g, " ");
}
