# REST API contract

This is the contract between `api/app/routes/*` (implementation) and
`frontend/` (consumer). Both are built in parallel against this document.
Small deviations get reconciled at integration time — this is the shared
starting point, not a frozen spec.

All routes are prefixed `/api`. Dashboard routes authenticate via the
`acs_session` cookie (see `api/app/deps.py:current_user`). Agent/MCP routes
authenticate via `Authorization: Bearer <token>` (see
`api/app/deps.py:current_request_context`). Never accept a client-supplied
`user_id`/`agent_id`/`merchant_id` as identity on either surface.

## Health

- `GET /api/health` → `{status, shopify_configured, razorpay_configured, ollama_model}`.
  No auth. Useful for confirming which integrations are live before debugging.

## Auth

- `POST /api/auth/register` `{email, password, display_name?}` → sets
  `acs_session` cookie, returns `{user_id, email}`
- `POST /api/auth/login` `{email, password}` → sets cookie, returns
  `{user_id, email}`
- `POST /api/auth/logout` → clears cookie
- `GET /api/auth/me` → `{user_id, email, display_name, role, shopify_customer_id}`

Roles: the **first** account to register becomes `admin`; every later account is
`customer`. There is no `role` field on the register request — it is decided
server-side, because a client-supplied role would be a bypassable boundary.
Registering a customer also auto-creates their spending Policy (inherited from
the admin's active policy) and attempts to mirror them into Shopify as a
Customer record; a Shopify refusal is logged and does not fail registration.

Admin-only routes (403 for a customer, via `api/app/deps.py:current_admin`):
`POST /api/merchants`, `POST /api/merchants/{id}/shopify/connect`,
`POST /api/merchants/{id}/razorpay/connect`,
`POST /api/merchants/{id}/shopify/sync`, `POST /api/agents`,
`POST /api/agents/{id}/grants`, `POST /api/agents/{id}/assign`,
`POST /api/grants/{id}/revoke`, `POST /api/policies`, `PUT /api/policies`.

## Merchants

- `POST /api/merchants` `{name}` → creates a Merchant owned by
  `current_user`. Returns merchant detail.
- `GET /api/merchants` → list merchants owned by `current_user`
- `GET /api/merchants/{id}` → detail including connection status:
  `{id, name, status, shopify: {connected, shop_domain, connected_at}, razorpay: {connected, key_id, connected_at}, last_synced_at}`
- `POST /api/merchants/{id}/shopify/connect` `{shop_domain, access_token}` →
  stores the token encrypted (`security/encryption.py`), marks connected,
  triggers an initial catalog sync. Returns updated connection status.
- `POST /api/merchants/{id}/shopify/sync` → re-runs catalog sync, returns
  `{products_synced, variants_synced, last_synced_at}`
- `GET /api/merchants/{id}/shopify/status` → sync state for the dashboard's
  "Data Synchronization" screen (prompt.md §40): counts + `webhook_status` +
  `sync_errors` + `stale_resources`. **Do not fabricate these numbers** — if
  Shopify isn't connected, return zeros/empty, not placeholder data.
- `POST /api/merchants/{id}/razorpay/connect` `{key_id, key_secret, webhook_secret}`
  → stores key_secret/webhook_secret encrypted, key_id in plaintext (not a
  secret). Returns updated connection status.
- `GET /api/merchants/{id}/razorpay/status` → `{connected, key_id, connected_at}`

Note on credential resolution at runtime: for this build, the MCP/agent
runtime resolves Shopify/Razorpay credentials from process environment
variables (`agent_commerce.config`), not from the per-merchant encrypted DB
columns above — see `docs/ARCHITECTURE.md` "Single-merchant credential
resolution" for why. The `/connect` endpoints above exist so the dashboard can
record and display connection status (and so the schema is ready for a
multi-tenant credential-resolution follow-up); they do not change which
credentials the running MCP server actually uses.

## Agents & delegated grants

- `POST /api/agents` `{name, description?}` → creates an Agent owned by
  `current_user`
- `GET /api/agents` → list
- `POST /api/agents/{agent_id}/grants` `{merchant_id, scopes: [...], expires_at?, max_transaction_amount?, daily_spend_limit?, approval_threshold?, allowed_categories?, blocked_categories?}`
  → creates an AgentGrant, returns `{grant_id, session_token}` — `session_token`
  is shown **exactly once**; it's the bearer token for MCP/agent calls. Only
  its hash is stored (`identity/grants.py:create_agent_session`).
- `GET /api/agents/{agent_id}/grants` → list grants (never includes the raw
  token, only whether a session exists)
- `POST /api/grants/{grant_id}/revoke` → sets status to `revoked`
- `DELETE /api/grants/{grant_id}` → hard-deletes the grant if nothing
  references it (no `AgentSession`, no `Cart`/`Checkout`/`Approval` created
  under it); otherwise falls back to the same effect as `revoke` above and
  reports `{"outcome": "revoked", "grant": {...}}` instead of
  `{"outcome": "deleted", ...}` — the response always says honestly which one
  happened (`identity/agents.py:delete_agent_grant`).
- `DELETE /api/agents/{agent_id}` → hard-deletes the agent. Only succeeds when
  it has zero grants at all, active or revoked — 409
  (`InvalidStateTransitionError`) otherwise; delete or let its grants be
  revoked first.
- `GET /api/agents` → agents the caller can act with. For an admin that is the
  agents they own; for a customer it is the agents they hold an ACTIVE grant on
  (they own none, so filtering by ownership alone would return an empty list).
- `GET /api/agents/customers` → **admin only**. Customer accounts available to
  assign.
- `POST /api/agents/{agent_id}/assign` `{user_id, scopes?, expires_at?, max_transaction_amount?, daily_spend_limit?, approval_threshold?}`
  → **admin only**. Lets a customer use one of the admin's agents. Mechanically
  an `AgentGrant` whose `user_id` is the *customer* — which is what that column
  already means (`identity/grants.py` sets `RequestContext.user_id =
  grant.user_id`), so the customer's own carts, checkouts, approvals, policy and
  daily-spend all apply. One agent can serve many customers, isolated from each
  other by the usual `require_ownership` checks. Re-assigning an
  already-assigned customer is idempotent (`already_assigned: true`).

## Policies (versioned — see `policy/versioning.py`)

- `GET /api/policies/active` → current active Policy for `current_user`
- `POST /api/policies` `{max_transaction_amount, daily_spend_limit, approval_threshold, allowed_categories, blocked_categories, require_approval_for_new_merchant}`
  → `create_initial_policy` (400 if one already exists — use PUT instead)
- `PUT /api/policies` same body → `create_new_version`; old version is
  deactivated, existing Approvals keep their original `policy_version`
- `GET /api/policies/history` → all versions, newest first

## Approvals

- `GET /api/approvals?status=pending` → list Approval rows for
  `current_user` (default: pending only)
- `GET /api/approvals/{id}` → full detail matching the Purchase Approval UI
  (prompt.md §42): merchant name, product/line items, quantity, total,
  currency, policy limits, `reason_codes`, `explanation` (from
  `policy/evaluator.py:explain`)
- `POST /api/approvals/{id}/decide` `{approve: bool}` → calls
  `commerce/checkout.py:decide_approval` with `source="dashboard"`; a stale
  checkout raises `ApprovalInvalidatedError` → surface as 409 with the "price
  changed" message

An external MCP client can also read and decide approvals, via the
`list_approvals` / `get_policy` (`approval:read`) and `decide_approval`
(`approval:decide`) tools rather than these routes — same underlying function,
but audited with `source="mcp"` so a self-approval stays distinguishable from a
human dashboard decision. `approval:decide` is in no default scope set and is
rejected outright by `POST /api/agents/{id}/assign`; see
`docs/MCP_CLIENTS.md` and `docs/ARCHITECTURE.md` "MCP boundary".

## Transactions (checkout/order lifecycle — dashboard "Transactions" +
"Failed transactions" pages, prompt.md §43/§44)

- `GET /api/transactions?status=&merchant_id=` → list checkouts for
  `current_user` (or, for a merchant-scoped admin view, all checkouts for a
  merchant the user owns) with `{checkout_id, merchant_name, status, total_amount, currency, created_at}`
- `GET /api/transactions/{checkout_id}` → full detail + timeline: checkout
  snapshot, policy decision, approval, Razorpay order/payment state, Shopify
  order state, and the ordered list of AuditEvents for this
  `resource_id=checkout_id` (prompt.md §44's timeline)

## Chat (the dashboard's agent console)

Conversations are persisted server-side (`db/models.py:Conversation` — one
row per `agent_id`+`user_id` pairing, storing the OpenAI/Ollama-format message
list as JSONB). Pass `conversation_id` to continue a specific thread; omit it
to start a new one. The request body's own `conversation` array is kept only
as a fallback for a caller that hasn't adopted `conversation_id` yet — once
`conversation_id` is given, the persisted row's `.messages` is authoritative
and the request-body array is ignored.

- `POST /api/chat/{agent_id}` `{message, conversation_id?, conversation?, provider?, model?}` →
  runs one turn of the bounded tool-calling loop (`agent/runtime.py:run_agent_turn`).
  `provider` is `"ollama"` (default) or `"groq"`; `model` optionally overrides
  that provider's configured default. Returns
  `{final_response, stopped_reason, steps[], conversation[], conversation_id, agent, merchant_id, provider, model}`.
  `steps` lists every tool call the turn made, including denials and failures.
- `POST /api/chat/{agent_id}/action` `{tool, arguments, conversation_id?, conversation?}` →
  invokes ONE tool directly, for UI buttons ("Add to cart", "Buy now").
  Deliberately does not go through the LLM (a click is unambiguous intent),
  but does go through the same `mcp.tools.execute_tool` choke point, so
  validation, scopes, ownership, policy, idempotency and audit all still
  apply — a button cannot bypass an approval the agent would have needed.
  The call is appended to the conversation (persisted, if `conversation_id`
  was given) so the agent can see what a button did on the next turn.
- `POST /api/chat/{agent_id}/confirm-payment`
  `{checkout_id, razorpay_order_id, razorpay_payment_id, razorpay_signature}` →
  the browser callback after Razorpay Checkout.js reports success. See
  "Paying without a webhook" below.
- `GET /api/chat/{agent_id}/conversations` → this user's past conversations
  with this agent, newest-active first: `[{id, updated_at, preview}]`.
  `preview` is the last message's content, truncated — the full transcript
  needs the detail endpoint below.
- `GET /api/chat/conversations/{conversation_id}` → full message history for
  one persisted conversation: `{id, agent_id, messages[], updated_at}` — how
  the frontend actually resumes a past thread.
- `DELETE /api/chat/conversations/{conversation_id}` → hard-deletes it. No
  downstream FK references a conversation, so this is always a real delete,
  never a fallback-to-revoke like the agent-grant deletes above.

Both `steps[].tool_output` and `search_catalog` results carry merchandising
fields (`image_url`, `image_alt`, `online_store_url`) so the UI can render real
product cards rather than prose.

## Paying without a webhook

Razorpay cannot reach a webhook URL on `localhost`, so the push path never fires
in local development. The pull path covers it, and both funnel through the same
`razorpay/reconciliation.py:apply_payment_state`, so they can never disagree
about what a valid transition is:

1. `complete_checkout` creates the real Razorpay order server-side and returns
   `razorpay_order_id` + `razorpay_key_id` (the LLM never sees or sets the
   amount).
2. The browser opens Razorpay Checkout.js (`frontend/lib/razorpay.ts`) — the
   only supported way to actually pay a test order; there is no server-side
   "capture this" API.
3. `POST /api/chat/{agent_id}/confirm-payment` HMAC-verifies the returned triple
   (`razorpay/verification.py:verify_razorpay_payment_signature`) and then
   **re-reads the real status from Razorpay**. The browser's claim of success is
   never trusted: a valid signature only decides *which* payment to reconcile,
   so a forged or replayed callback cannot mark an unpaid order captured.
   A forged signature returns 401.

`get_payment_status` also triggers the same pull reconciliation for any
non-terminal payment, so polling alone will eventually settle a payment whose
webhook never arrived.

## Growth & Campaigns (merchant-companion agent — admin only)

All routes below are **admin only** (403 for a customer) and act on the
admin's own merchant (the most recently created one they own — same
resolution `assign_customer` uses). None of them read or write anything
about a customer's cart/checkout/approval; this is a separate, store-wide
concern from the shopper-facing routes above. See
`docs/ARCHITECTURE.md` "Merchant companion agent" and
`sdk/agent_commerce/commerce/growth.py`.

- `GET /api/growth/insights?window_days=30` → `{window_days, current_period: {revenue, order_count, aov}, prior_period: {...}}`,
  computed directly from `ShopifyPort.list_orders` — never a fabricated number.
- `GET /api/growth/customer-segments` → `{total_customers, loyal_customer_count, loyal_customer_min_orders, loyal_customers: [...]}`.
- `GET /api/growth/campaigns` → list Campaign rows for the merchant, newest first.
- `GET /api/growth/campaigns/{id}` → single Campaign detail.
- `POST /api/growth/campaigns/{id}/decide` `{approve: bool}` → the admin's
  approve/reject decision. A campaign can only move `draft` → `admin_approved`
  or `rejected`; deciding an already-decided campaign is a 409
  (`InvalidStateTransitionError`).
- `POST /api/growth/campaigns/{id}/launch` → creates the **real** Shopify
  discount code (`discountCodeBasicCreate`). Only works on a campaign already
  `admin_approved` — a `draft` or `rejected` campaign 409s. On a Shopify
  failure the campaign moves to `failed` with `failure_reason` set, never
  silently to `active`.
- `POST /api/growth/campaigns/{id}/reverse` → deactivates the campaign's real
  Shopify discount code (`discountCodeDeactivate`) and moves it to `reversed`.
  Only works on a campaign that is `active` — 409 otherwise. On a Shopify
  failure the campaign stays `active` (never marked reversed while the
  discount is still live). Dashboard-only: there is no MCP tool for this, the
  same human-only asymmetry as `decide`.
- `DELETE /api/growth/campaigns/{id}` → hard-deletes the campaign row. Only
  allowed from `draft`, `rejected`, or `failed` — an `active` campaign has a
  live discount code and must be `reverse`d first, and a `reversed` one keeps
  its historical record rather than being deletable at all. 409
  (`InvalidStateTransitionError`) on any other status.
- `GET /api/growth/metrics-snapshot?window_days=30` → records a fresh
  `MetricsSnapshot` for the window (tagged `post_campaign` if the merchant has
  an `active` campaign, else `baseline`) and returns
  `{insights, history: [...]}` so the dashboard can chart revenue before/after
  a campaign.
- `POST /api/growth/seed-data` `{order_count, confirm: true}` → creates
  `order_count` clearly-tagged (`acs-synthetic`) synthetic historical orders
  (via Shopify's `orderCreate` migration mutation, not a real checkout) so
  analytics has data to compute against. `confirm` must be `true` or the call
  422s — this is a deliberate speed bump since it can write to a real,
  connected Shopify store, not just the demo catalog. **Not exposed in the
  dashboard UI** (deliberately — this is a testing/demo aid, not a control an
  admin should reach for casually); call it directly or via the
  `seed_synthetic_data` MCP tool.
- `POST /api/growth/seed-data/cleanup` → permanently removes every
  `acs-synthetic`-tagged order/customer this merchant's seed-data calls have
  created (`ShopifyPort.delete_synthetic_data`). Same admin-only,
  not-exposed-in-the-UI treatment as `seed-data` itself.

A merchant-companion `Agent` (created via `POST /api/agents` with
`{"kind": "merchant_companion"}`) chats through the same
`POST /api/chat/{agent_id}` endpoint as a shopper agent, but with its own
system prompt and a tool list narrowed to `get_growth_insights`,
`get_customer_segments`, `propose_campaign`, `launch_campaign`,
`seed_synthetic_data` — see `agent/prompts.py:MERCHANT_COMPANION_SYSTEM_PROMPT`.
The narrowed tool list is a UX choice only; the real boundary is that its
`AgentGrant.scopes` hold `analytics:read`/`campaign:write`/`data:seed_write`
and none of the shopper scopes, so it cannot move money and a shopper agent
cannot reach growth tools, enforced by `mcp.tools.execute_tool`.

## Audit

- `GET /api/audit?merchant_id=&resource_id=&limit=` → raw AuditEvent list,
  scoped to `current_user` unless the user owns the queried merchant

## Webhooks (no cookie/bearer auth — verified by provider signature instead)

- `POST /api/webhooks/shopify` → HMAC-SHA256 base64 via
  `X-Shopify-Hmac-Sha256`; dedupe via `WebhookEvent`
- `POST /api/webhooks/razorpay` → HMAC-SHA256 hex via `X-Razorpay-Signature`;
  dedupe via `WebhookEvent`

## MCP

- `/mcp` — the official MCP SDK's streamable-HTTP ASGI app, mounted directly
  (not reimplemented). Bearer-token identity resolution happens per-call
  inside each tool handler via `ctx.headers` (see `mcp/server.py`), not at the
  mount boundary — MCP's own handshake has no room for a custom auth
  dependency the way a REST route does.

## Error shape

Every `AgentCommerceError` subclass maps to a JSON body
`{"error": exc.code, "message": exc.message, ...exc.context}` and an HTTP
status: `NotFoundError`→404, `ValidationError`→422, `AuthorizationError` (and
subclasses `OwnershipError`/`ScopeError`/`PolicyDeniedError`)→403,
`ApprovalRequiredError`/`ApprovalInvalidatedError`→409,
`InvalidStateTransitionError`→409, `IdempotencyConflictError`→409,
`ConfigurationError`→503, everything else→500.

## Customer Support (support agent — customer tickets + admin queue)

Base: `/api/support`. Auth is the dashboard `acs_session` cookie (same as
Chat/Approvals); `ask` additionally acts under an agent grant resolved
server-side from `agent_id` -- never from client-supplied scopes.

| Method & path | Who | Body / params | Returns |
| --- | --- | --- | --- |
| `POST /ask` | any user holding a grant for `agent_id` | `{agent_id, message, order_id?, idempotency_key?}` | Support outcome: `{intent, intent_confidence, action (AUTO_HANDLE/ESCALATE), action_reason, rule, risk_level, reply, evidence[], ticket_required, ticket_persisted, ticket?, ticket_draft?, order_facts_attached}` — deterministic, no LLM |
| `POST /tickets` | grant holder (`agent_id`) or merchant owner (`merchant_id`) | `{message, subject?, intent?, order_id?, agent_id? \| merchant_id?, idempotency_key?}` | The created ticket (`status: "open"`) |
| `GET /tickets` | admin: own merchants' queue; customer: own tickets | `?status=open\|in_progress\|resolved\|closed`, `?merchant_id=` (admin) | `{tickets[], count}` |
| `GET /tickets/{id}` | ticket raiser, or owning merchant admin | — | Ticket (404 if neither -- indistinguishable) |
| `PATCH /tickets/{id}` | **admin (merchant owner) only** | `{status, resolution_note?}` | Updated ticket; illegal transitions return 409 (`invalid_state_transition`) |

Ticket shape: `{ticket_id, merchant_id, user_id, agent_id, order_id,
subject, message, intent, intent_label, status, priority, source_action
(ESCALATE|MANUAL), policy_reason, intent_confidence, resolution_note,
resolved_by_user_id, resolved_at, details{evidence_doc_ids}, created_at,
updated_at}`. Agents (MCP/REST chat) can create and read tickets but can
never PATCH them.

MCP surface (same dispatcher/scopes): `support_ask` (`support:read`),
`create_support_ticket` (`support:write`), `get_support_ticket`,
`list_support_tickets` (`support:read`); resources `support://tickets` and
`support://tickets/{ticket_id}`. See `docs/SUPPORT_AGENT.md`.
