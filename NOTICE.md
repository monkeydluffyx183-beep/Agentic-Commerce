# Provenance & combination notes

This repository is a **combination** of the author's two earlier projects
into one completed system, plus a partially-implemented SDK skeleton that
this work superseded. Everything below is by the same author
(`PR-HARIHARAN`); source repositories are credited here for traceability.

## Sources

1. **`agent_commerce`** — <https://github.com/PR-HARIHARAN/agent_commerce>
   The complete Agent Commerce control plane: SDK (`core/`, `identity/`,
   `policy/`, `commerce/`, `shopify/`, `razorpay/`, `mcp/`, `agent/`,
   `audit/`, `security/`, `db/`), FastAPI REST API (`api/`), Next.js
   dashboard (`frontend/`), Alembic migrations, docker-compose, docs, and
   test suites. **This is the base of the present repository** (the `sdk/`,
   `api/`, `frontend/`, `tests/`, `docs/` trees), taken at its `main`
   branch state. Fixes applied while combining: `sqlalchemy[asyncio]`
   extra in `sdk/pyproject.toml` (the async engine needs `greenlet`, which
   the bare `sqlalchemy` requirement does not pull).

2. **`customer_support_agent`** —
   <https://github.com/PR-HARIHARAN/customer_support_agent>
   Autonomous customer-support agent + evaluation harness (LangGraph
   workflow, intent classification benchmarked from majority/centroid
   baselines up to a calibrated dual ensemble, FAISS historical-resolution
   retrieval, AUTO_HANDLE/ESCALATE decision policy, Ragas/LLM-judge
   evaluation) built on American Airlines Twitter conversations for the
   Hiver take-home. **Its design and core modules are ported** into
   `sdk/agent_commerce/support/` and adapted to e-commerce (see
   `docs/SUPPORT_AGENT.md` for the mapping and what intentionally changed:
   dependency-free TF-IDF centroid classifier and sparse retrieval instead
   of SetFit/FAISS, LangGraph made optional with an identical plain
   executor, airline intents re-cut as commerce-support intents, KB demo
   policies instead of mined tweets). Its datasets, trained models, and
   notebooks were *not* copied -- they are airline-specific and large; the
   concepts and policy rules were re-implemented against this codebase's
   dispatcher/scopes/audit/DB conventions.

3. **This repository's original partial SDK** (the starting commit on
   `agent-commerce-sdk-integration-f5d02`): an initial architecture sketch
   (`core/types|errors|protocols`, `identity/`, `shopify/`, `razorpay/`,
   `mcp/tools`, `client.py`, `setup.py`) written from the same design
   documents. It was **superseded by source (1)**, which implements the
   same architecture completely and consistently (notably: DB-backed
   models, `core/ports.py` DTOs instead of the sketch's `protocols.py`,
   session-bound `execute_tool`). The sketch's `setup.py` packaging was
   replaced by `sdk/pyproject.toml`. Nothing from the sketch was lost that
   the complete implementation doesn't already provide.

## What is new in this combination

- `sdk/agent_commerce/support/` — the ported support agent (taxonomy,
  classifier, policy, retrieval/KB, workflow, ticket service, eval harness,
  golden set) as a first-class SDK package.
- Wiring: `support:read`/`support:write` scopes + `AgentKind.SUPPORT`
  (`core/types.py`), `SupportTicket` model + Alembic migration
  `f7a1c9d2e3b4`, four MCP tools + two MCP resources through the existing
  dispatcher, audit events, `SUPPORT_*` config thresholds, `support`
  chat persona prompt + dashboard chat routing, REST `/api/support/*`
  routes, dashboard **Support tickets** page + nav, Agents-page kind
  option, `AgentCommerce.support` facade namespace, `scripts/support_demo.py`,
  `scripts/eval_support.py`, seed-script support agent.
- `tests/support/` (54 tests), `docs/SUPPORT_AGENT.md`, and the support
  sections of `README.md` / `docs/ARCHITECTURE.md` / `docs/API_CONTRACT.md`.

## License

MIT -- see `LICENSE`. The upstream projects above are the same author's
work; if you reuse this combined tree, keep this notice with it.
