# Agent Commerce dashboard

Next.js (App Router) dashboard for the Agent Commerce SDK — merchant
onboarding, agent/policy management, approvals, transactions, audit log, and
the shopper-facing agent chat. See the repo root [`README.md`](../README.md)
and [`docs/ARCHITECTURE.md`](../docs/ARCHITECTURE.md) /
[`docs/API_CONTRACT.md`](../docs/API_CONTRACT.md) for what this talks to.

## Stack

Next.js 16 (App Router), React 19, TypeScript, Tailwind CSS 4, `react-markdown`
for chat rendering. No state library or fetch library — API calls go through
the hand-rolled wrapper in `lib/api.ts`.

## Running locally

```bash
npm install
npm run dev
```

Visit `http://localhost:3000`. The backend (see repo root README, step 6)
must be running first — set `NEXT_PUBLIC_API_BASE_URL` in `.env.local` if it
isn't at the default `http://localhost:8000`.

## Structure

- `app/page.tsx` — public landing page.
- `app/(auth)/login`, `app/(auth)/register` — email/password auth against
  `/api/auth/login` and `/api/auth/register`. Session is a signed
  `acs_session` cookie; every API call sends `credentials: "include"`.
- `app/onboarding` — first-run wizard behind `RequireAuth`: create merchant +
  connect Shopify, review granted scopes, run/inspect the initial catalog
  sync, connect Razorpay (test mode keys), configure the agent policy
  (limits, categories, approval threshold), and a confirmation screen — the
  MCP endpoint is already live at that point, there is no separate "enable"
  step.
- `app/dashboard` — everything behind `RequireAuth` + `MerchantProvider`:
  - `page.tsx` — overview; customers see a "chat with your agent" card,
    admins see Shopify/Razorpay/MCP connection status tiles plus links to
    approvals/transactions.
  - `shopify/`, `razorpay/` — connection management (admin-only).
  - `agents/` — create agents, issue scoped grants/bearer tokens with spend
    limits, assign an agent to a customer (admin-only).
  - `mcp/` — static info page describing the live MCP endpoint.
  - `policies/` — view/edit the active policy and its version history (both
    roles).
  - `approvals/`, `transactions/` — list + detail views, including a
    transaction timeline (both roles).
  - `failed-transactions/` — merges several status-filtered queries
    client-side (admin-only).
  - `audit/` — raw audit event log with filters (admin-only).
  - `chat/` — the shopper-facing agent chat.

## The chat + payment flow

`chat/page.tsx` talks to a real Ollama `qwen2.5:7b` backend agent. Tool
results (products, cart, checkout, payment) render as structured cards
(`ProductCard`, `CartPanel`, ...) rather than LLM prose, so a price or
availability shown to the shopper is always the backend's value, never the
model's. Buttons in the UI call `/api/chat/{id}/action` directly — the same
`execute_tool` choke point the LLM path uses, so scope/policy/idempotency/
audit apply identically to a button click.

Payment uses Razorpay Checkout.js, loaded lazily via `lib/razorpay.ts`. The
returned `(order_id, payment_id, signature)` triple is posted to
`/api/chat/{agent}/confirm-payment`, which HMAC-verifies it server-side and
then re-reads live status from Razorpay — the browser's claim of success is
never trusted on its own.

## Backend integration

- `lib/config.ts` — `API_BASE_URL` from `NEXT_PUBLIC_API_BASE_URL` (default
  `http://localhost:8000`); `MCP_ENDPOINT_URL` is `${API_BASE_URL}/mcp`.
- `lib/api.ts` — shared `fetch` wrapper (`api.get/post/put/delete`), always
  `credentials: "include"`, parses the backend's uniform
  `{error, message, ...context}` error body into a typed `ApiError`
  (`isApprovalInvalidated` covers the 409 fingerprint-mismatch case).
- `lib/types.ts` — mirrors `docs/API_CONTRACT.md`; intentionally loose on a
  few shapes (Agent, AgentGrant, Approval, TransactionDetail) where the exact
  backend field names weren't pinned down — see comments in the file.
- `lib/auth-context.tsx`, `lib/merchant-context.tsx` — session/role and
  active-merchant state, respectively.
