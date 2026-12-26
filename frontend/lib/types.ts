// Types mirror docs/API_CONTRACT.md. Where the contract describes a shape
// loosely (e.g. "full detail matching the Purchase Approval UI") rather than
// giving exact field names, the type below is intentionally permissive (extra
// optional fields + an index signature) so the UI can render real backend
// data under several plausible field names without guessing wrong and
// crashing. These spots are called out in comments and should be tightened
// once the real backend responses are confirmed.

export type UserRole = "admin" | "customer";

export interface AuthUser {
  user_id: string;
  email: string;
  display_name?: string | null;
  /** Set by the backend from the stored account -- never chosen client-side. */
  role: UserRole;
  shopify_customer_id?: string | null;
}

/** A shopper an admin can assign to an agent (GET /api/agents/customers). */
export interface CustomerSummary {
  user_id: string;
  email: string;
  display_name?: string | null;
  shopify_customer_id?: string | null;
  created_at?: string;
}

export interface ShopifyConnection {
  connected: boolean;
  shop_domain?: string | null;
  connected_at?: string | null;
}

export interface RazorpayConnection {
  connected: boolean;
  key_id?: string | null;
  connected_at?: string | null;
}

export interface Merchant {
  id: string;
  name: string;
  status: string;
  shopify: ShopifyConnection;
  razorpay: RazorpayConnection;
  last_synced_at?: string | null;
}

// GET /api/merchants/{id}/shopify/status
// Contract only guarantees "counts + webhook_status + sync_errors +
// stale_resources"; exact key names are a guess. The UI renders this
// generically (see components/SyncStatusPanel) so it displays whatever the
// backend actually sends rather than assuming specific keys.
export interface ShopifySyncStatus {
  connected?: boolean;
  shop_domain?: string | null;
  last_synced_at?: string | null;
  webhook_status?: unknown;
  sync_errors?: unknown;
  stale_resources?: unknown;
  [key: string]: unknown;
}

export interface ShopifySyncResult {
  products_synced: number;
  variants_synced: number;
  last_synced_at: string;
  [key: string]: unknown;
}

// Agent/AgentGrant shapes are not given explicit field lists in the contract
// beyond the create-request bodies; guessed response shapes below.
export type AgentKind = "shopper" | "merchant_companion" | "support";

export interface Agent {
  id: string;
  name: string;
  description?: string | null;
  kind?: AgentKind;
  created_at?: string;
  [key: string]: unknown;
}

export interface AgentGrant {
  id?: string;
  grant_id?: string;
  merchant_id: string;
  scopes: string[];
  status?: string;
  expires_at?: string | null;
  max_transaction_amount?: number | null;
  daily_spend_limit?: number | null;
  approval_threshold?: number | null;
  allowed_categories?: string[] | null;
  blocked_categories?: string[] | null;
  has_session?: boolean;
  created_at?: string;
  [key: string]: unknown;
}

export interface Policy {
  id?: string;
  version?: number | string;
  policy_version?: number | string;
  max_transaction_amount: number;
  daily_spend_limit: number;
  approval_threshold: number;
  allowed_categories: string[];
  blocked_categories: string[];
  require_approval_for_new_merchant: boolean;
  is_active?: boolean;
  created_at?: string;
  [key: string]: unknown;
}

// GET /api/approvals/{id} — shape guessed to match prompt.md §42's fields
// (merchant name, product, quantity, total, currency, policy limits,
// reason_codes, explanation). Rendered defensively in the approval detail
// page since exact key names aren't pinned down by the contract text.
export interface ApprovalLineItem {
  product_name?: string;
  title?: string;
  quantity?: number;
  [key: string]: unknown;
}

export interface Approval {
  id: string;
  status: string;
  merchant_id?: string;
  merchant_name?: string;
  checkout_id?: string;
  /** The agent whose grant created this purchase. Needed to drive the
   *  payment endpoints (/api/chat/{agent_id}/...) from the approvals page. */
  agent_id?: string;
  /** Live Checkout.status from the server (e.g. "APPROVED", "PAID"), not an
   *  inference from the approval's own status -- an approval can be APPROVED
   *  while the checkout is still unpaid. */
  checkout_status?: string;
  product_name?: string;
  quantity?: number;
  total_amount?: number;
  amount?: number;
  currency?: string;
  max_transaction_amount?: number;
  approval_threshold?: number;
  policy_limits?: Record<string, unknown>;
  policy_version?: string | number;
  reason_codes?: string[];
  explanation?: string;
  line_items?: ApprovalLineItem[];
  created_at?: string;
  decided_at?: string;
  [key: string]: unknown;
}

export interface TransactionSummary {
  checkout_id: string;
  merchant_name: string;
  status: string;
  total_amount: number;
  currency: string;
  created_at: string;
}

export interface AuditEvent {
  id?: string;
  timestamp: string;
  request_id?: string;
  session_id?: string;
  user_id?: string;
  agent_id?: string;
  merchant_id?: string;
  source?: string;
  action: string;
  resource_type?: string;
  resource_id?: string;
  input_hash?: string;
  policy_version?: string;
  policy_decision?: string;
  approval_id?: string;
  shopify_resource_id?: string;
  razorpay_order_id?: string;
  razorpay_payment_id?: string;
  result?: string;
  failure_reason?: string;
  metadata?: Record<string, unknown>;
  [key: string]: unknown;
}

// Growth / merchant-companion agent (docs/API_CONTRACT.md "Growth & Campaigns")

export interface GrowthPeriodSummary {
  revenue: string;
  order_count: number;
  aov: string;
}

export interface GrowthInsights {
  window_days: number;
  current_period: GrowthPeriodSummary;
  prior_period: GrowthPeriodSummary;
}

export interface LoyalCustomer {
  customer_id: string;
  email?: string | null;
  display_name?: string | null;
  orders_count: number;
  total_spent: string;
}

export interface CustomerSegments {
  total_customers: number;
  loyal_customer_count: number;
  loyal_customer_min_orders: number;
  loyal_customers: LoyalCustomer[];
}

export type CampaignStatus =
  | "draft"
  | "admin_approved"
  | "rejected"
  | "active"
  | "failed"
  | "reversed";

export interface Campaign {
  id: string;
  type: string;
  status: CampaignStatus;
  title: string;
  rationale: string;
  target_segment: Record<string, unknown>;
  discount_percent?: string | null;
  shopify_discount_code?: string | null;
  failure_reason?: string | null;
  created_at: string;
  decided_at?: string | null;
  launched_at?: string | null;
  reversed_at?: string | null;
}

export interface MetricsSnapshot {
  id: string;
  campaign_id?: string | null;
  period_start: string;
  period_end: string;
  revenue: string;
  order_count: number;
  aov: string;
  source: "baseline" | "post_campaign";
}

export interface MetricsSnapshotResponse {
  insights: GrowthInsights;
  history: MetricsSnapshot[];
}

// Customer-support tickets (support/service.py). `status` moves only via a
// human admin (PATCH /api/support/tickets/{id}); agents raise/read tickets.
export type SupportTicketStatus = "open" | "in_progress" | "resolved" | "closed";

export interface SupportTicket {
  ticket_id: string;
  merchant_id: string;
  user_id: string;
  agent_id?: string | null;
  order_id?: string | null;
  subject?: string | null;
  message: string;
  intent: string;
  intent_label: string;
  status: SupportTicketStatus;
  priority: string;
  source_action: string;
  policy_reason?: string | null;
  intent_confidence?: number | null;
  resolution_note?: string | null;
  resolved_by_user_id?: string | null;
  resolved_at?: string | null;
  details: Record<string, unknown>;
  created_at?: string | null;
  updated_at?: string | null;
}

export interface SupportTicketList {
  tickets: SupportTicket[];
  count: number;
}

// GET /api/transactions/{checkout_id} — "full detail + timeline"; exact
// top-level key names for each section are guessed (checkout/policy/approval/
// shopify/razorpay). Rendered defensively.
export interface TransactionDetail {
  checkout_id: string;
  status?: string;
  user?: Record<string, unknown>;
  agent?: Record<string, unknown>;
  merchant?: Record<string, unknown>;
  checkout?: Record<string, unknown>;
  amount?: number;
  total_amount?: number;
  currency?: string;
  policy?: Record<string, unknown>;
  approval?: Record<string, unknown>;
  shopify?: Record<string, unknown>;
  shopify_state?: Record<string, unknown>;
  razorpay?: Record<string, unknown>;
  razorpay_state?: Record<string, unknown>;
  timeline: AuditEvent[];
  [key: string]: unknown;
}
