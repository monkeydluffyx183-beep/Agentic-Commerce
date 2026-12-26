# Agent Commerce SDK — Architecture

One sentence: install our SDK on a Shopify merchant, connect Razorpay, and
expose the merchant's commerce capabilities through MCP so AI agents can shop
and transact on behalf of users under explicit authorization and policy.

## Component diagram

```
                         AI AGENT (Qwen2.5:7b via Ollama, or any external MCP client)
                                          |
                                          v
                              UNIFIED MCP SERVER  (sdk/agent_commerce/mcp/)
                              official `mcp` SDK, streamable-HTTP, mounted at /mcp
                                          |
                                          v
                    +---------------------+----------------------+
                    |                                             |
                    v                                             v
        mcp.tools.execute_tool                          api/app/routes/*  (REST, dashboard)
        (single dispatch choke point)                              |
                    |                                             |
                    +---------------------+----------------------+
                                          |
                                          v
                         AGENT COMMERCE SDK  (sdk/agent_commerce/)
          commerce/ (catalog, cart, checkout, orders, inventory, fingerprint)
          identity/ (users, agents, grants, scopes)
          policy/   (engine, evaluator, rules, versioning)
          audit/    (ledger, decisions, events)
          security/ (validation, idempotency, signatures, encryption)
                                          |
                    +---------------------+----------------------+
                    |                                             |
                    v                                             v
        shopify/ (ShopifyPort impl)                    razorpay/ (RazorpayPort impl)
        real Admin API GraphQL client                  real razorpay-python client
        or shopify/demo_data.py fallback                or razorpay/factory.py NullClient
                    |                                             |
                    v                                             v
             Shopify commerce state                       Razorpay payment state
                    |                                             |
                    +---------------------+----------------------+
                                          |
                                          v
                                  PostgreSQL (via SQLAlchemy 2.x async + Alembic)
```

Business logic lives ONLY in `sdk/agent_commerce/`. `api/app/` (REST) and
`sdk/agent_commerce/mcp/server.py` (MCP transport) are both thin callers of
the same SDK functions — neither reimplements commerce/policy/audit logic
(prompt.md §61).

## Data flow: a purchase

```
User NL request
  -> Agent (Qwen2.5:7b) selects tool via Ollama function-calling
  -> mcp.tools.execute_tool validates input (security/validation.py, allowlist)
  -> checks scope (identity/scopes.py) against the caller's AgentGrant
  -> commerce/catalog.py queries Shopify (real or demo), upserts local projection
  -> commerce/cart.py / checkout.py build a Shopify Draft Order -> trusted total
  -> commerce/fingerprint.py hashes {merchant, currency, total, line_items}
  -> policy/engine.py evaluates ALLOW / REQUIRES_APPROVAL / DENY from DB state only
  -> [if REQUIRES_APPROVAL] Approval row created, bound to the fingerprint;
     user approves via dashboard -> commerce/checkout.py:decide_approval
  -> mcp.tools._h_complete_checkout re-verifies the fingerprint one more time
     (commerce/checkout.py:verify_approval_for_payment) -- catches a price
     change between approval and payment (prompt.md §21/§30)
  -> razorpay/client.py creates a real Razorpay Order (amount from the
     Checkout row, NEVER from the LLM) -> Payment row PENDING
  -> Razorpay webhook (signature-verified, deduped via WebhookEvent) updates
     Payment -> CAPTURED/FAILED
  -> commerce/orders.py completes the Shopify Draft Order into a real Shopify
     Order only after CAPTURED is confirmed
  -> audit/ledger.py has recorded every step above as an AuditEvent
```

## Database ERD (see `sdk/agent_commerce/db/models.py` for the authoritative schema)

```
User ──1:N── Agent ──1:N── AgentGrant ──N:1── Merchant
                              │
                              ├─1:N─ AgentSession (bearer token hash)
                              │
User ──1:N── Policy (versioned, immutable once superseded)
User ──1:N── Cart ──1:N── CartItem ──N:1── ProductVariant ──N:1── Product ──N:1── Merchant
User ──1:N── Checkout ──N:1── Cart
Checkout ──1:N── Approval
Checkout ──1:1── RazorpayOrderRecord
Checkout ──1:N── Payment
Checkout ──0:1── Order (created once payment is first attempted)
(*)  ──N:N── AuditEvent (free-form FK-less columns: user_id/agent_id/merchant_id/resource_id)
WebhookEvent (dedup ledger, unique on (source, event_id))
IdempotencyRecord (dedup ledger, unique on (scope, idempotency_key))
```

Ownership rule enforced everywhere a resource is loaded by id:
`identity/grants.py:require_ownership(requesting_user_id, resource_user_id=...)`.

## SDK package structure

Matches the tree in `prompt.md` §7 exactly — see `sdk/agent_commerce/`. One
addition not in the original spec: `shopify/factory.py`, `shopify/demo_data.py`,
`razorpay/factory.py`, `security/encryption.py`, `policy/versioning.py`,
`identity/auth.py`, `core/ports.py`, `agent/types.py` — these are
implementation details the spec's tree didn't enumerate but that the
architecture requires (see "Ambiguities resolved" below).

## Shopify integration boundary

**In scope (real Admin API, GraphQL, `shopify/client.py`):**
products, variants, collections/category, pricing, inventory reads, Draft
Order creation/refresh/completion (used as our checkout vehicle), order
reads, webhook verification (HMAC-SHA256 base64, `X-Shopify-Hmac-Sha256`).

**Deliberately out of scope — cart mirroring via Storefront API.** A cart in
this system (`commerce/cart.py`) is pure local control-plane state (quantities
against variants already known from `commerce/catalog.py`'s Admin API sync).
It is never mirrored to a live Shopify Storefront cart. Reason: our payment
flow always goes through Razorpay, never Shopify's native checkout — a
Storefront cart's `checkout_url` would be dead functionality. Shopify becomes
authoritative at exactly the moment we commit to a purchase, which is what
`commerce/checkout.py:create_checkout` does by building a real Shopify Draft
Order. This avoids requiring a second Shopify credential (Storefront API
token) for a boundary with no functional payoff, in keeping with prompt.md
§70 ("simple modular architecture over microservices", "least privilege over
unrestricted tools"). `core/ports.py:ShopifyPort` has no `create_cart`/
`add_cart_lines`/etc — this was removed deliberately, not an oversight.

**Demo fallback (`shopify/demo_data.py`, `shopify/factory.py`):** when
`SHOPIFY_SHOP_DOMAIN`/`SHOPIFY_ACCESS_TOKEN` are unset, `build_shopify_client`
returns `DemoShopifyClient` — a Faker-generated, dynamically randomized
catalog (never a hardcoded "winning product", prompt.md §58) satisfying the
exact same `ShopifyPort` protocol. This lets every layer above Shopify
(commerce, policy, MCP, agent runtime, dashboard) run and be demoed before
real credentials exist (prompt.md §72). `shopify/client.py` (the real
Admin API implementation) is unaffected and activates automatically the
moment credentials are set. `DemoShopifyClient` is a process-wide singleton
(not constructed per-request) so demo product/variant ids stay stable across
calls within a run.

**Single-merchant credential resolution (current build):** `AppConfig` reads
Shopify/Razorpay credentials from process environment variables — one
merchant per running instance. `db.models.Merchant` already has
per-merchant encrypted credential columns and `/api/merchants/{id}/*/connect`
routes exist so the dashboard's onboarding flow (prompt.md §39) and schema are
multi-tenant-ready, but the running MCP/agent path does not yet resolve
credentials per-merchant-row — it always uses the single env-configured
merchant. Documented here rather than silently implemented as multi-tenant,
since prompt.md's demo flow (§59) and first vertical slice (§67) are
single-merchant.

## Razorpay integration boundary

**In scope:** Order creation (`client.order.create`), fetch, Payment fetch,
signature verification (`client.utility.verify_payment_signature`/
`verify_webhook_signature` — both HMAC-SHA256 hex per Razorpay's documented
scheme), webhook processing + reconciliation.

**Deliberately out of scope:** refunds, payouts, settlements, subscriptions —
Razorpay's own MCP server and API already cover these; duplicating them here
would violate prompt.md §12/§38. Our Razorpay layer exists only to support
the control-plane's `complete_checkout`/`get_payment_status` tools.

**No demo fallback for Razorpay** (unlike Shopify): `razorpay/factory.py`
returns a `NullRazorpayClient` when unconfigured — every method raises
`ConfigurationError` with the exact "Razorpay Test Mode integration is ready
to wire..." message from prompt.md §49, rather than faking a payment result.
Money movement is never simulated (prompt.md §27/§58).

### Paying without a webhook

Razorpay cannot reach a callback URL on `localhost`, so the push path never
fires in local development. Two paths exist and both funnel through
`razorpay/reconciliation.py:apply_payment_state`, so they can never disagree on
what a valid transition is:

- **Push** — a signature-verified webhook at `POST /api/webhooks/razorpay`.
- **Pull** — `reconcile_from_live_fetch` asks Razorpay
  `order.payments(order_id)` directly. Triggered by `get_payment_status` for any
  non-terminal payment, and by the browser confirm below. When multiple payment
  attempts exist for one order, the pull path prefers a `captured` payment over
  any other status rather than just taking the most recent attempt.

Razorpay's webhook payload has no field guaranteed to be a stable, distinct
event id, so `webhooks.py` dedupes on the SHA-256 hash of the raw request body
as `WebhookEvent.event_id`. Flagged in the module docstring as worth
revisiting if real webhook traffic shows a reliable distinct id is always
present.

A Razorpay order is only an *intent*; something must pay it, and Razorpay
exposes no server-side "capture this test order" API (verified:
`payment.createPaymentJson` 404s). So the browser opens real Checkout.js
(`frontend/lib/razorpay.ts`), and `POST /api/chat/{id}/confirm-payment`
HMAC-verifies the returned `(order_id, payment_id, signature)` triple and then
**re-reads the live status from Razorpay**. The browser's claim of success is
never trusted: a valid signature only selects *which* payment to reconcile, so a
forged or replayed callback cannot mark an unpaid order captured (prompt.md §27
— `Payment.status` is only ever set from a verified Razorpay response).

## MCP boundary

Our MCP server (`mcp/server.py`) exposes only the commerce-level tool
allowlist in `mcp/schemas.py` / `identity/scopes.py:TOOL_REGISTRY` — no raw
GraphQL, no raw HTTP, no arbitrary Razorpay API passthrough (prompt.md §33).
Built on the official `mcp` Python SDK's low-level `Server` (not the
`@tool()` decorator wrapper — see `mcp/server.py`'s module docstring for why:
schema-shape control matters here since the same `ToolSpec.input_schema` is
also sent to Ollama's function-calling API). Every `tools/call` and
`resources/read` independently resolves `Authorization: Bearer <token>` to a
`RequestContext` via `identity/grants.py` — there is no session-wide "logged
in merchant" (prompt.md §34).

Read-only MCP resources (`resources/read`): `merchant://catalog`,
`merchant://policies`, `user://orders/{id}`, `checkout://{id}`,
`transaction://{id}`.

### External clients (Claude, ChatGPT) get the same surface, not a privileged one

Because the transport is standard streamable-HTTP MCP with bearer auth, an
external client (Claude Desktop/Code, ChatGPT in Developer Mode, anything
else speaking MCP) drives the identical tool set the dashboard chat does —
through the identical `execute_tool` choke point, with the same validation,
scope checks, policy engine and audit writes. There is no separate "external
API" with different rules. Per-client setup is in `docs/MCP_CLIENTS.md`.

Three tools exist specifically so an external client is not a dead end where
the dashboard would have carried on: `list_approvals` and `get_policy`
(`Scope.APPROVAL_READ`, read-only, scoped to the caller's own `user_id`) let
it see that a purchase is blocked and explain why using the real configured
limits rather than guessing; `decide_approval` (`Scope.APPROVAL_DECIDE`) lets
it approve in-chat.

**`Scope.APPROVAL_DECIDE` is a deliberate, opt-in weakening of the two-party
gate, and is treated as such.** The approval threshold's value comes from a
human deciding in a surface the agent cannot reach; granting this scope to the
agent that proposes purchases lets it approve its own request. So:

- it is in **no** default scope set (`api/app/routes/agents.py:_CUSTOMER_SCOPES`
  excludes it), and
- `POST /api/agents/{id}/assign` **rejects it outright** — an agent assigned to
  a customer can never hold it, even if a request body explicitly asks for it.
  It is only ever appropriate on a grant a person drives personally.

What survives regardless of the scope, verified in
`tests/security/test_approval_scope_isolation.py`: `require_ownership` still
means an agent can only decide its *own* user's approvals; the
stale-fingerprint check still invalidates an approval whose checkout price
moved, so self-approval cannot rescue a changed cart; and
`commerce/checkout.py:decide_approval` records `source="mcp"` (vs.
`"dashboard"`) so a self-approval stays permanently distinguishable from a
human decision in the audit ledger.

## User → agent delegation model

```
User (dashboard login, email+bcrypt password)
  -> Agent (a named, user-controlled identity — not the LLM itself)
    -> AgentGrant (scopes, merchant_id, optional tighter limits, expiry, status)
      -> AgentSession (bearer token; only its SHA-256 hash is stored)
```

`identity/auth.py` (bcrypt password hashing) is a separate concern from the
grant/session bearer-token chain above — it authenticates a human at the
dashboard login form; it plays no part in resolving an agent's
`RequestContext`.

Every MCP/agent-facing request resolves `user_id, agent_id, merchant_id,
agent_grant_id, scopes, session_id, request_id` from the bearer token alone
(`identity/grants.py:resolve_request_context`) — never from a client-supplied
header (prompt.md §16/§34).

### Two account roles

`core/types.py:UserRole` — `ADMIN` operates the store (connects Shopify/Razorpay,
registers agents, edits policy); `CUSTOMER` shops. One login form serves both:
the role lives on the `User` row and is decided at registration (first account
becomes admin, everyone after is a customer). It is never read from a request
body or a login form, since a self-selected role would be trivially bypassable.

Enforcement is `api/app/deps.py:current_admin` (403 for a customer), layered on
top of `current_user` rather than replacing it — most routes legitimately serve
both roles. Hiding a nav item in the dashboard is presentation, not security.

**One agent, many customers.** Assignment needed no data-model change:
`AgentGrant.user_id` was already the *delegating principal*, and
`identity/grants.py:resolve_request_context` sets
`RequestContext.user_id = grant.user_id`. So issuing a grant on an admin's agent
with the customer's `user_id` makes every downstream ownership check, policy
lookup, approval, and daily-spend calculation resolve to that customer.
Customers remain isolated from each other by the same `require_ownership` checks
that separate any two users.

**Deleting is hard-delete-when-safe, else revoke.** `AgentGrant`/`Agent` rows
have no `ondelete="CASCADE"` on their referencing FKs
(`AgentSession.agent_grant_id`, `Cart.agent_id`, `Checkout.agent_id`,
`Approval.agent_id`, `AgentGrant.agent_id`) — a hard delete on a grant/agent
that anything still references would fail at the DB level.
`identity/agents.py:delete_agent_grant` checks first: no `AgentSession` and
no `Cart`/`Checkout`/`Approval` under that exact agent+user pairing means a
real `DELETE`; otherwise it falls back to the existing revoke behavior and
reports which one happened (`{"outcome": "deleted" | "revoked"}`) rather than
silently downgrading a delete request into a revoke with no explanation.
`delete_agent` similarly only succeeds when the agent has zero grants at all,
active or revoked.

## Agent console (the dashboard chat)

`api/app/routes/chat.py` exposes `agent/runtime.py:run_agent_turn` over HTTP so
the dashboard can drive the same bounded Ollama loop an external MCP client
would. Two entry points, one choke point:

- **Chat** (`POST /api/chat/{id}`) — the LLM proposes tool calls.
- **Actions** (`POST /api/chat/{id}/action`) — a UI button invokes one tool
  directly, *without* the LLM. A click is unambiguous intent; re-deriving it
  through a model would add latency and a chance of different arguments. It
  still routes through `mcp.tools.execute_tool`, so scope/ownership/policy/
  idempotency/audit apply identically — a button cannot bypass an approval.

Action results are appended to the returned conversation transcript. Without
that, the agent is blind to button-driven state: asked "what is in my cart?"
right after a click it would have no cart id in context.

**Conversations are persisted**, not client-held. `db/models.py:Conversation`
is one row per `(agent_id, user_id)` pairing — a single JSONB column holding
the OpenAI/Ollama-format message list, the same "one blob column" pattern as
`Checkout.line_items_snapshot`/`Campaign.target_segment` rather than a
normalized per-message table, since nothing here ever needs to query into an
individual message. `api/app/routes/chat.py` is the only writer: given a
`conversation_id` it loads that row (ownership-checked against `user_id`) and
treats its `.messages` as authoritative, ignoring the request body's own
`conversation` array (kept only for a caller that hasn't adopted
`conversation_id` yet); given none, it creates a fresh row. Both the chat and
action endpoints write `conversation.messages` back after every turn.
`GET /api/chat/{agent_id}/conversations` lists a user's past threads
(newest-active first, via `TimestampMixin`'s `onupdate=utcnow`) for a
"resume" UI; `GET /api/chat/conversations/{id}` returns the full history to
actually resume one. Deleting a conversation is always a real hard delete —
unlike `AgentGrant`, nothing else has a foreign key into `Conversation`.

## Policy engine

Deterministic, no LLM involvement (`policy/rules.py` + `policy/evaluator.py`):
scope check → inventory check → category allow/block → max transaction →
daily spend limit → approval threshold → new-merchant-requires-approval.
Most restrictive outcome wins (DENY > REQUIRES_APPROVAL > ALLOW). Every rule
contributes typed `Evidence` consumed verbatim by
`audit/decisions.py:build_decision_record` — the explanation string
(`policy/evaluator.py:explain`) only ever renders facts already in that
evidence list (prompt.md §22/§57).

Policies are versioned and immutable once superseded
(`policy/versioning.py`): changing a limit creates version N+1; existing
Approval rows keep the `policy_version` active when they were created
(prompt.md §41).

An `AgentGrant` may narrow (never widen) the active Policy's limits —
`policy/engine.py:_tighter`/`build_policy_snapshot`. Numeric limits use
`_tighter` (min of the two); `allowed_categories` uses set intersection, so a
grant can only shrink the category list, never add a category the base
policy doesn't already allow.

## Audit event model

Append-only `AuditEvent` rows (`audit/ledger.py`), field set exactly matching
prompt.md §31. Canonical action-name constants live in `audit/events.py` so
`action` values never drift into ad-hoc strings. `mcp/tools.py` writes one
audit event per tool call plus intermediate events (POLICY_EVALUATED,
CHECKOUT_CREATED, APPROVAL_REQUESTED, RAZORPAY_ORDER_CREATED, ...) so a single
`checkout_id` has a full timeline (`audit/ledger.py:list_for_transaction`).

## MCP tools (prompt.md §36, first set only — §67/§36's "later" set is not implemented)

| Tool | Scope | Risk | Mutating | Policy check |
|---|---|---|---|---|
| search_catalog | catalog:read | READ | no | no |
| get_product | catalog:read | READ | no | no |
| get_inventory | inventory:read | READ | no | no |
| get_cart | cart:read | READ | no | no |
| create_cart | cart:write | LOW_WRITE | yes | no |
| add_to_cart | cart:write | LOW_WRITE | yes | no |
| remove_from_cart | cart:write | LOW_WRITE | yes | no |
| update_cart | cart:write | LOW_WRITE | yes | no |
| create_checkout | checkout:create | MONEY | yes | evaluates policy as part of the call |
| get_checkout | cart:read | READ | no | no |
| refresh_checkout | checkout:create | LOW_WRITE | yes | no |
| request_purchase_approval | payment:request | MONEY | yes | yes |
| complete_checkout | payment:request | MONEY | yes | yes (re-verifies fingerprint) |
| get_order | orders:read | READ | no | no |
| get_payment_status | orders:read | READ | no | no |
| get_order_history | orders:read | READ | no | no |
| get_customer_profile | profile:read | READ | no | no |

## Money and inventory correctness

Three defects found against the live store, each fixed at the boundary rather
than the call site, and each worth stating as an invariant:

- **Currency is never assumed.** `ProductVariant.price` is Shopify's legacy
  `Money` scalar — a bare decimal with no currency. The adapter previously
  hardcoded `"INR"`, so a USD store's $699.95 was recorded as ₹699.95 and
  compared against INR policy limits. `shopify/client.py` now reads
  `shop { currencyCode }` once (cached) and threads it through;
  `adapters.py:_require_currency` *raises* rather than defaulting when Shopify
  returns no currency.
- **"Untracked" is not "zero".** Shopify reports `inventoryQuantity: 0` for
  variants with `inventoryItem.tracked: false`, even though they are freely
  sellable — which made the policy engine deny legitimate purchases with
  `INSUFFICIENT_INVENTORY`. `inventory_tracked` is now carried through to
  `policy/engine.py`, which passes `None` for untracked variants so
  `rule_inventory_available` skips the check (what its `is not None` guard was
  always for).
- **API version must be pinned deliberately.** Requesting an unsupported Admin
  API version does not error — Shopify silently serves the oldest supported one
  (requesting `2025-01` was answered by `2025-10`, per the
  `X-Shopify-API-Version` response header), so the app can run a schema it never
  asked for. Pinned to `2026-01`.

Products also carry `image_url`/`image_alt`/`online_store_url` from
`featuredImage`, so the chat UI renders real product cards instead of the model's
prose description of them — which additionally removes a hallucination surface,
since prices and availability shown to a shopper are the backend's values.

**Money quantization.** `core/types.py:money_str()` quantizes a `Decimal` for
hashing/display. A `Decimal` freshly constructed in Python code and one
re-read from Postgres for the same amount are not guaranteed to have the same
internal scale, so `checkout/fingerprint.py` always calls `money_str()` before
hashing rather than hashing a `Decimal` directly — skipping that step is the
kind of bug that would only surface as an intermittent fingerprint mismatch.

**Enum columns.** `db/models.py`'s `_str_enum` helper works around a real bug:
declaring an enum column as plain `String` silently loses its Python enum
type on reload from the DB (you get back a string, not the enum member).
`_str_enum` fixes the column type declaration so enum columns round-trip
correctly.

**Windows event loop.** psycopg's async driver cannot run under Windows'
default `ProactorEventLoop`; `run_api.py` installs a `SelectorEventLoop`
factory (see "Start the backend" in the README) rather than relying on
`asyncio.set_event_loop_policy`, since uvicorn's own Windows loop_factory
would otherwise override a policy-based setting silently.

## Capability matrix

| Capability | Owner |
|---|---|
| Products, variants, catalog, inventory, orders | Shopify |
| Cart (pre-checkout quantities) | Our SDK (local, see boundary above) |
| Checkout (Draft Order), order completion | Shopify (via our orchestration) |
| Payment, payment status, payment webhooks/verification | Razorpay |
| Identity, agent grants, policy, approval, audit, reconciliation, MCP | Our SDK |

## Credential requirements

- **Shopify** (optional for this build — demo catalog active without it):
  `SHOPIFY_SHOP_DOMAIN`, `SHOPIFY_CLIENT_ID`, `SHOPIFY_CLIENT_SECRET` (a Dev
  Dashboard app installed on the store, Admin API scopes per `.env.example`).

  **The app mints its own Admin API token rather than reading a static one.**
  Shopify stopped issuing non-expiring tokens for custom apps in January 2026;
  every token the client-credentials grant returns lasts ~24h (`expires_in:
  86399`), so a token pasted into `SHOPIFY_ACCESS_TOKEN` breaks the app
  overnight — observed directly as a 401 mid-session.
  `shopify/tokens.py:get_access_token` exchanges the client credentials for a
  token, caches it keyed by shop domain, and refreshes 5 minutes before
  expiry. The cache is module-level rather than per-client on purpose:
  `api/app/deps.py:get_shopify_port` builds a fresh `ShopifyClient` per
  request, so an instance-level cache would mint a new token on every call.
  An `asyncio.Lock` per shop means N concurrent cold requests mint once, not
  N times.

  `graphql.py:execute` additionally re-mints **once** on a 401 and retries,
  because a token can be invalidated server-side (secret rotated, app
  reinstalled) before our own expiry estimate elapses. A 403 is deliberately
  not retried — that is a scope/permission refusal, and a fresh token would be
  refused identically.

  A static `SHOPIFY_ACCESS_TOKEN` still takes precedence when set, so an
  existing setup keeps working and a specific token can be pinned; a pinned
  token is never refreshed. Note the grant requires app and store to be in the
  same Shopify organization — a store created outside the Dev Dashboard's *Dev
  stores* page is refused regardless of credential correctness.
- **Razorpay TEST MODE** (provided, confirmed `rzp_test_...` prefix):
  `RAZORPAY_KEY_ID`, `RAZORPAY_KEY_SECRET`, and `RAZORPAY_WEBHOOK_SECRET` are
  all set in `.env` — real order creation/fetch, payment reconciliation, and
  webhook signature verification are all exercised against the real test-mode
  API in `tests/razorpay/test_razorpay_testmode.py`.

## First vertical slice status (prompt.md §67)

Shopify(demo) → Catalog → MCP → Qwen2.5:7B → search_catalog → get_product →
create_cart → create_checkout → policy → approval: all SDK-layer code exists
(`commerce/*`, `policy/*`, `mcp/tools.py`, `mcp/server.py`). Agent runtime
(`agent/*`) and the FastAPI app that serves it are implemented in parallel —
see task list / final integration report for verified-vs-pending status.

## Merchant companion agent (admin-facing growth/revenue persona)

A second, distinct agent persona alongside the shopper agent documented
above — not in the original prompt.md spec, added on top of the same
Protocol/MCP-tool/scope architecture rather than as a one-off script. Where
the shopper agent buys on a user's behalf under policy/approval, the
merchant companion reads a merchant's real Shopify order/customer data,
surfaces growth insights, and proposes (never autonomously launches)
campaigns like loyalty discounts.

```
ADMIN (dashboard chat, same UI shell as the shopper chat)
  -> merchant-companion Agent (Agent.kind = "merchant_companion")
    -> AgentGrant scoped to analytics:read / campaign:write / data:seed_write
      -> agent/runtime.py:run_agent_turn(tool_names=..., system_message=...)
        -> mcp.tools.execute_tool (same choke point, same scope check)
          -> commerce/growth.py
            -> ShopifyPort.list_orders / list_customers / create_discount_code
```

**Why the same `run_agent_turn`, not a second loop.** `agent/runtime.py`'s
bounded Ollama tool-calling loop had no persona-specific logic baked in
except the full tool list and one hardcoded system prompt. Adding optional
`tool_names`/`system_message` parameters (defaulting to the original shopper
behavior) let a second persona reuse the identical loop, step-logging, and
error handling — no rearchitecture. The narrowed tool list passed to Ollama
is a UX/latency optimization only, never the security boundary: it changes
what the model is offered, not what `execute_tool` will accept.

**Why three new scopes, not one.** `Scope.ANALYTICS_READ` (read-only
insights/segments), `Scope.CAMPAIGN_WRITE` (create a real Shopify discount
code), and `Scope.DATA_SEED_WRITE` (create synthetic orders/customers) are
deliberately separate and independently grantable — an admin can authorize a
companion agent to read insights and draft campaigns without also
authorizing it to mutate real store data, and vice versa. None of the three
overlaps with the shopper scopes (`cart:*`, `checkout:*`, `payment:*`), so a
shopper-scoped grant can never reach a growth tool and a growth-scoped grant
can never move money — enforced by `mcp.tools.execute_tool`'s scope check,
verified in `tests/security/test_growth_scope_isolation.py`.

**The campaign state machine mirrors the payment approval flow on purpose.**
`Campaign.status`: `draft` → (`admin_approved` | `rejected`) → (`active` |
`failed`) — see `core/types.py:CAMPAIGN_TRANSITIONS` and
`commerce/growth.py`. `propose_campaign` (an MCP tool, callable by the agent)
only ever writes a `draft` row; there is deliberately no MCP tool that can
promote a draft. `decide_campaign` is called only from
`api/app/routes/growth.py` — a human dashboard action, exactly mirroring how
only `commerce/checkout.py:decide_approval` moves an `Approval` out of
`PENDING`. `launch_campaign` (the only function that calls
`ShopifyPort.create_discount_code`) requires the campaign to already be
`admin_approved` AND the caller to hold `Scope.CAMPAIGN_WRITE` — neither
condition alone is sufficient, the same double-gate `complete_checkout` uses
for payments (policy AND approval).

**Synthetic data is explicit, tagged, and creation-only.**
`seed_synthetic_data` (`Scope.DATA_SEED_WRITE`) exists because a freshly
connected or demo store may have too little order history for insights to
say anything. Every synthetic order/customer it creates is tagged
`acs-synthetic` (`commerce/growth.py:SYNTHETIC_DATA_TAG`) so an admin can
find and remove them later, and `POST /api/growth/seed-data` requires an
explicit `confirm: true` — this can write to a real, connected store's data,
not just the demo catalog, so it is never triggered silently.

Against a real store, `shopify/client.py:seed_synthetic_orders` creates
orders via Shopify's `orderCreate` mutation — the mechanism intended for
importing an order that already happened elsewhere (e.g. a POS/legacy-system
migration), so it never charges anyone or goes through Shopify Payments,
unlike faking a Draft Order completion (which would look like a real
checkout occurred). Each seeded order is tagged, dated in the recent past,
and attached to a randomly chosen real product and a freshly created
synthetic customer. `shopify/demo_data.py`'s `DemoShopifyClient` seeds the
same shape of data purely in-memory, since its whole catalog/history is
already synthetic by construction.

This is a testing/demo capability, not something a store operator should
reach for casually, so it is deliberately **not exposed in the dashboard
UI** — only via `POST /api/growth/seed-data` directly or the
`seed_synthetic_data` MCP tool, both still gated by `Scope.DATA_SEED_WRITE`.
`POST /api/growth/seed-data/cleanup` (`ShopifyPort.delete_synthetic_data`,
same not-in-the-UI treatment) permanently removes every `acs-synthetic`
order/customer this merchant has seeded, for symmetry with the seed call.

**Campaigns can be reversed or deleted, with different rules for each.**
`CampaignStatus.REVERSED` is a new terminal state
(`CAMPAIGN_TRANSITIONS[ACTIVE] = {REVERSED}`) reached only via
`commerce/growth.py:reverse_campaign`, which requires `Scope.CAMPAIGN_WRITE`
AND the campaign to be `active`, then calls
`ShopifyPort.deactivate_discount_code(campaign.shopify_discount_id)` —
Shopify's real `discountCodeDeactivate` mutation, so a reversed campaign's
code stops working in the store, not just locally. On a Shopify failure the
campaign stays `active` (never marked reversed while the discount is still
live), the same "never silently succeed" discipline `launch_campaign` uses.
This is dashboard-only, like `decide_campaign` — there is no MCP tool for
reversal, so an agent can propose and (once approved) trigger a launch, but
only a human can undo one.

A companion function, `delete_campaign`, hard-deletes a `Campaign` row, but
only from `CAMPAIGN_DELETABLE_STATUSES` (`draft`/`rejected`/`failed`) —
`active` must be reversed first (deleting it would orphan a still-redeemable
discount code with no local record of it), and `reversed` is deliberately
*not* deletable either, since it is meant to be kept as the historical record
of what happened, distinct from a campaign that never went anywhere.

`Campaign.shopify_discount_id` (the discount node's Shopify gid, distinct
from `shopify_discount_code`, the human-typed redemption code) was added
specifically so `reverse_campaign` has something to pass to
`deactivate_discount_code` — Shopify's discount-deactivation mutation takes
the node id, not the code string.

**Metrics snapshots, not a live-computed "growth from the agent" number.**
`MetricsSnapshot` rows (`source="baseline"` vs. `"post_campaign"`) are
recorded explicitly via `GET /api/growth/metrics-snapshot`, not derived
implicitly, so the dashboard's growth chart only ever compares two windows
that were actually captured, and only labels a reading `post_campaign` when
a `Campaign` was genuinely `active` at capture time — never an inferred
causal claim beyond that.

## Ambiguities resolved (prompt.md §71.21)

1. **Checkout representation** — Shopify Draft Order (Admin API), not
   Storefront Cart→Checkout, since we need a completion path that isn't
   Shopify Payments (Razorpay captures first) and a precise, fingerprintable
   total. See "Shopify integration boundary" above.
2. **Cart architecture** — local-only, no Storefront cart mirroring (above).
3. **Demo/no-credential operation** — `DemoShopifyClient` (dynamic Faker
   catalog) + `NullRazorpayClient` (fails loudly, never fakes payment).
4. **Credential storage** — `security/encryption.py` (Fernet, key derived
   from `APP_SECRET_KEY`) for the `Merchant.*_encrypted` columns; env vars
   remain the source the running MCP/agent path actually reads from (see
   "Single-merchant credential resolution" above). Its own docstring flags
   that this is "not a substitute for a real secrets manager"; rotating
   `APP_SECRET_KEY` invalidates every already-encrypted merchant credential,
   forcing a reconnect.
5. **Dashboard vs. agent identity** — two separate mechanisms
   (`api/app/deps.py:current_user` vs `current_request_context`); never
   conflated.
6. **MCP server implementation** — low-level `Server`, not the `@tool()`
   decorator, to guarantee wire-schema parity with what's sent to Ollama.

## Customer support agent (support persona)

The third persona, ported from the author's `customer_support_agent`
project (see `NOTICE.md`). Full design: `docs/SUPPORT_AGENT.md`. The points
that interact with the rest of this document:

- **Same dispatcher, disjoint scopes.** `support_ask`,
  `create_support_ticket`, `get_support_ticket`, `list_support_tickets`
  (`identity/scopes.py`) require `support:read`/`support:write` -- scopes in
  no shopper or companion default set. `support_ask` is LOW_WRITE because an
  ESCALATE outcome persists a `SupportTicket` *only* when the grant also
  holds `support:write`; read-only grants receive a ticket draft instead.
- **No LLM authority, again.** The workflow (`support/graph.py`) classifies,
  retrieves, applies `support/policy.py`, and drafts the reply from
  retrieved KB evidence + ownership-verified order facts. The chat persona
  (kind `support`, `agent/prompts.py:SUPPORT_SYSTEM_PROMPT`) may only relay
  that reply; the MCP tool description forbids adding policies/refund
  promises beyond it. This mirrors the shopper rule that the LLM never
  authorizes payment: the support agent never authorizes a refund either --
  refund execution is a policy ESCALATE to a human.
- **Tickets are SDK-owned state** (`support_tickets`, migration
  `f7a1c9d2e3b4`): raiser user + merchant + optional agent/order, intent,
  source action, priority (from policy risk), policy reason, lifecycle
  `OPEN -> IN_PROGRESS -> RESOLVED -> CLOSED` enforced by
  `SUPPORT_TICKET_TRANSITIONS`. Agents create/read their own; only the
  merchant-owner admin transitions (REST `PATCH`, dashboard Support page) --
  the propose/approve split used for approvals and campaigns.
- **Audit**: `SUPPORT_ASKED` (every turn, with intent/action/rule metadata),
  `SUPPORT_AUTO_HANDLED`, `SUPPORT_ESCALATED`, `SUPPORT_TICKET_CREATED`,
  `SUPPORT_TICKET_UPDATED`, plus the per-tool `TOOL_SUPPORT_*` events --
  support decisions are reconstructable from the ledger like policy ones.
- **Retrieval/classification are dependency-free ports**: TF-IDF prototype
  centroids + sparse cosine replace the original's SetFit/FAISS stack so the
  persona runs in CI and minimal installs; LangGraph is an optional extra
  (`sdk[support]`) with an identical plain executor fallback. The eval
  harness (`scripts/eval_support.py`, golden set in
  `support/data/golden_set.csv`) carries over the original's
  accuracy/macro-F1/confusion reporting in pure Python.
