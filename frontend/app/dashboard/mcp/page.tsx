"use client";

import { useMerchant } from "@/lib/merchant-context";
import { MCP_ENDPOINT_URL } from "@/lib/config";

export default function McpConnectionPage() {
  const { selected } = useMerchant();

  return (
    <div className="max-w-2xl space-y-6">
      <div>
        <h1 className="text-2xl font-semibold text-zinc-900 dark:text-zinc-50">
          MCP connection
        </h1>
        <p className="mt-1 text-sm text-zinc-500">
          {selected?.name ?? "No merchant selected"}
        </p>
      </div>

      <div className="card space-y-4">
        <div className="flex items-center gap-2 text-sm font-medium text-green-700 dark:text-green-400">
          <span>✓</span>
          <span>MCP Active</span>
        </div>
        <p className="text-sm text-zinc-600 dark:text-zinc-400">
          The unified MCP server is mounted directly by the backend (official
          MCP SDK, streamable-HTTP transport) — there is no separate
          &quot;enable&quot; step. Point any MCP-compatible agent client at:
        </p>
        <code className="block rounded-md bg-zinc-100 p-3 text-sm dark:bg-zinc-800">
          {MCP_ENDPOINT_URL}
        </code>
        <p className="text-sm text-zinc-600 dark:text-zinc-400">
          Authorization is per-call: every tool call resolves a bearer session
          token (issued when you create an agent grant under{" "}
          <span className="font-medium">Agents</span>) to a specific user /
          agent / merchant context. There is no global merchant session.
        </p>
      </div>

      <div className="card">
        <h2 className="text-lg font-medium">Available tools</h2>
        <p className="mt-1 text-sm text-zinc-500">
          The agent cannot call raw Shopify GraphQL, raw Razorpay APIs, or
          arbitrary HTTP — only this explicit allowlist.
        </p>
        <div className="mt-3 grid grid-cols-1 gap-2 sm:grid-cols-2">
          {[
            "search_catalog",
            "get_product",
            "get_inventory",
            "get_cart",
            "create_cart",
            "add_to_cart",
            "remove_from_cart",
            "update_cart",
            "create_checkout",
            "get_checkout",
            "refresh_checkout",
            "request_purchase_approval",
            "complete_checkout",
            "get_order",
            "get_payment_status",
            "get_order_history",
            "get_customer_profile",
          ].map((tool) => (
            <code
              key={tool}
              className="rounded-md bg-zinc-100 px-2 py-1 text-xs dark:bg-zinc-800"
            >
              {tool}
            </code>
          ))}
        </div>
      </div>
    </div>
  );
}
