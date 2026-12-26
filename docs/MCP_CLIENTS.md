# Connecting Claude and ChatGPT to this MCP server

The MCP server at `/mcp` is a standard streamable-HTTP MCP server with
bearer-token auth. Any MCP client can use it — nothing here is Claude- or
OpenAI-specific.

**Support as of writing:**

| Client | Supported | Notes |
|---|---|---|
| Claude Desktop / Claude Code | Yes | Can reach a local server via `mcp-remote`, or a public URL directly |
| ChatGPT | Yes, with conditions | **Remote-only** (cannot reach `localhost`), needs Developer Mode on a paid plan (Plus/Pro/Business) |
| Any other MCP client | Yes | Standard protocol, bearer token in `Authorization` |

---

## 1. Get a bearer token

Every MCP call authenticates as one `AgentGrant` — the token *is* the
authorization, and the scopes on that grant are the ceiling for everything the
client can do.

1. Log into the dashboard as an admin.
2. **Agents** → create an agent (or pick an existing one).
3. **Issue grant** → select the scopes you want this client to have → submit.
4. Copy the `session_token`. **It is shown exactly once** — only its SHA-256
   hash is stored, so it can never be re-read. Losing it means issuing a new grant.

### Which scopes to pick

For a personal shopping client (you drive it yourself in Claude/ChatGPT):

```
catalog:read  inventory:read  cart:read  cart:write
checkout:create  payment:request  orders:read  profile:read
approval:read
```

Add `approval:decide` **only** if you want to approve purchases from inside the
chat rather than the dashboard. Read the warning in section 5 first.

For a merchant growth client:

```
analytics:read  campaign:write
```

---

## 2. Expose the server (needed for ChatGPT, optional for Claude)

ChatGPT cannot reach `localhost`. Start the backend, then tunnel it:

```bash
# terminal 1 — the app
python run_api.py

# terminal 2 — public HTTPS URL
ngrok http 8000
```

ngrok prints a forwarding URL like `https://a1b2c3d4.ngrok-free.app`. Your MCP
endpoint is that URL **plus `/mcp`**:

```
https://a1b2c3d4.ngrok-free.app/mcp
```

Verify it before configuring any client:

```bash
curl https://a1b2c3d4.ngrok-free.app/api/health
```

> On the free ngrok tier the URL changes every restart, and you'll need to
> update the client config each time. A paid static domain or a real deployment
> avoids this. Also add the tunnel origin to `CORS_ORIGINS` in `.env` if you
> plan to use the dashboard through it too.

---

## 3. Claude

### Option A — Claude Desktop, local server (no tunnel)

Claude Desktop speaks stdio, so a local HTTP server needs the `mcp-remote`
bridge. Edit `claude_desktop_config.json`
(Windows: `%APPDATA%\Claude\claude_desktop_config.json`,
macOS: `~/Library/Application Support/Claude/claude_desktop_config.json`):

```json
{
  "mcpServers": {
    "agent-commerce": {
      "command": "npx",
      "args": [
        "mcp-remote@latest",
        "http://localhost:8000/mcp",
        "--header",
        "Authorization:${AUTH_HEADER}"
      ],
      "env": {
        "AUTH_HEADER": "Bearer PASTE_YOUR_SESSION_TOKEN_HERE"
      }
    }
  }
}
```

The token goes in `env`, not inline in `args` — `args` values are visible in
process listings.

Restart Claude Desktop. The tools appear under the connector/tools menu.

### Option B — Claude Code

```bash
claude mcp add --transport http agent-commerce https://YOUR-TUNNEL.ngrok-free.app/mcp \
  --header "Authorization: Bearer PASTE_YOUR_SESSION_TOKEN_HERE"
```

Then `/mcp` in Claude Code to confirm it connected.

---

## 4. ChatGPT

Requires **Developer Mode**, a paid plan, and a public HTTPS URL (section 2).
Do this on the web app — the mobile app can't add connectors.

1. **Settings → Connectors → Advanced → Developer Mode** and enable it.
   (In some builds this lives under *Security and login*.)
2. **Settings → Connectors → Create**.
3. Fill in:
   - **URL**: `https://YOUR-TUNNEL.ngrok-free.app/mcp`
   - **Transport / type**: `http` (not `sse`)
   - **Authentication**: custom header —
     `Authorization: Bearer YOUR_SESSION_TOKEN`
4. Save, then pick which tools to enable.
5. Start a **new** chat — tools often stay greyed out in an existing thread.

**If you see "This MCP server doesn't implement our specification":** Developer
Mode isn't actually on, or the URL is missing the `/mcp` path. `search`/`fetch`
tools are *not* required — that requirement was removed.

ChatGPT asks you to confirm each write action, which is a useful second layer
on top of the policy engine.

---

## 5. What a client can do — and the one scope to think about

Once connected, the full user-side surface is available: browse the real
catalog, build a cart, create a checkout at the real Shopify price, request
approval, pay via Razorpay, and read orders, payment status and the audit
timeline. Plus, for a merchant grant, growth insights and campaigns.

Everything runs through the same `execute_tool` choke point the dashboard uses —
same validation, same scope checks, same policy engine, same audit log. An MCP
client is not a privileged path.

### The `approval:decide` trade-off

Read this before granting it.

The approval threshold exists so that a purchase above your limit is decided by
a **human, in a surface the agent cannot reach**. Granting `approval:decide` to
the same agent that proposes purchases means that agent can approve its own
request — the threshold becomes a speed bump rather than a gate.

What still holds even with it granted:

- **Ownership** — an agent can only ever decide approvals belonging to its own
  grant's user. It can never touch another customer's.
- **Stale-price invalidation** — if the price moved after the approval was
  requested, deciding it still fails. Self-approval cannot rescue a changed cart.
- **Audit distinction** — an MCP-sourced decision is recorded with
  `source="mcp"`, so it is always distinguishable from a human dashboard
  approval in the ledger.

What is enforced structurally:

- `approval:decide` is in **no** default scope set.
- `POST /api/agents/{id}/assign` **rejects** it outright — an agent assigned to
  a customer can never receive it, even if explicitly requested.

Grant it only to a grant a person is driving personally. For an agent acting on
someone else's behalf, leave it off and let them approve in the dashboard.

---

## 6. Try it

Prompts that exercise the whole flow from a connected client:

```
What's in the catalog? Find me something under ₹2000.
```
```
Add that to a cart and create a checkout.
```
```
What are my spending limits, and does this purchase need approval?
```
```
Show me my pending approvals.
```

If you granted `approval:decide`:
```
Approve that purchase, then pay for it.
```

Otherwise the agent will tell you it's blocked and to approve in the dashboard —
which is the intended behaviour, not a failure.
