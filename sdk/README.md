# Agent Commerce SDK (`sdk/`)

The Python SDK for the Agentic Commerce control plane. Full documentation --
architecture, setup, MCP tools, security model -- lives in the repository
root [`README.md`](../README.md) and [`docs/`](../docs/ARCHITECTURE.md). This
file is the short map of the package itself.

## Install

```bash
pip install -e ./sdk            # core SDK
pip install -e ./sdk[support]   # + LangGraph backend for the support workflow
                                # (optional: without it the support graph runs
                                #  as an identical plain state machine)
```

## Package map (`agent_commerce/`)

| Package | What lives there |
| --- | --- |
| `core/` | Shared enums/value types (`types.py`), error hierarchy (`errors.py`), Shopify/Razorpay ports (`ports.py`) |
| `db/` | SQLAlchemy async models + engine/session factory (Postgres via psycopg) |
| `identity/` | Users, agents (shopper / merchant_companion / **support**), delegated grants + scopes (`scopes.py` is the tool↔scope/risk registry) |
| `policy/` | Deterministic spending-policy engine (pure rules, no LLM) |
| `commerce/` | Catalog projection, cart, checkout + fingerprinting, orders, growth campaigns |
| `shopify/` | Admin API GraphQL client, token minting/refresh, demo-catalog fallback |
| `razorpay/` | Orders, payments, signature verification, webhooks, reconciliation |
| `mcp/` | Unified MCP server (`/mcp`), the `execute_tool` dispatcher, tool schemas, read-only resources |
| `agent/` | Ollama/Groq tool-calling runtime + per-persona system prompts |
| `support/` | **Customer-support agent**: intent taxonomy + TF-IDF centroid classifier, grounded KB retrieval, AUTO_HANDLE/ESCALATE policy, LangGraph workflow, ticket service, golden-set eval |
| `audit/` | Append-only ledger + evidence-backed decision records |
| `security/` | Strict tool-input validation, idempotency, HMAC signatures, encryption |
| `client.py` | `AgentCommerce` facade (`catalog`, `cart`, `checkout`, `order`, `policy`, `audit`, `support`) routing through `mcp.tools.execute_tool` |

## Quick support example (no DB or credentials needed)

```bash
PYTHONPATH=sdk python -m agent_commerce.support ask "Where is my order?"
PYTHONPATH=sdk python -m agent_commerce.support eval
python scripts/support_demo.py "I was charged twice"
python scripts/eval_support.py
```

See [`docs/SUPPORT_AGENT.md`](../docs/SUPPORT_AGENT.md) for the support
persona's design.
