"use client";

import Link from "next/link";
import { usePathname, useRouter } from "next/navigation";
import { useAuth } from "@/lib/auth-context";
import { useMerchant } from "@/lib/merchant-context";

// `adminOnly` hides store-operator pages from shoppers. This is presentation
// only -- the real enforcement is api/app/deps.py:current_admin, which 403s a
// customer regardless of what the UI shows.
const NAV_ITEMS = [
  { href: "/dashboard", label: "Overview", adminOnly: true },
  { href: "/dashboard/shopify", label: "Shopify connection", adminOnly: true },
  { href: "/dashboard/razorpay", label: "Razorpay connection", adminOnly: true },
  { href: "/dashboard/mcp", label: "MCP connection", adminOnly: true },
  { href: "/dashboard/agents", label: "Agents", adminOnly: true },
  { href: "/dashboard/growth", label: "Growth", adminOnly: true },
  { href: "/dashboard/support", label: "Support tickets", adminOnly: false },
  { href: "/dashboard/chat", label: "Chat with agent", adminOnly: false },
  { href: "/dashboard/policies", label: "Policies", adminOnly: false },
  { href: "/dashboard/approvals", label: "Approvals", adminOnly: false },
  { href: "/dashboard/transactions", label: "Transactions", adminOnly: false },
  { href: "/dashboard/failed-transactions", label: "Failed transactions", adminOnly: true },
  { href: "/dashboard/audit", label: "Audit", adminOnly: true },
];

export function DashboardNav() {
  const pathname = usePathname();
  const { user, logout } = useAuth();
  const { merchants, selectedId, selectMerchant, loading } = useMerchant();
  const router = useRouter();

  const isAdmin = user?.role === "admin";
  const navItems = NAV_ITEMS.filter((item) => isAdmin || !item.adminOnly);

  async function onLogout() {
    await logout();
    router.push("/login");
  }

  return (
    <aside className="flex w-64 shrink-0 flex-col border-r border-zinc-200 bg-white dark:border-zinc-800 dark:bg-zinc-950">
      <div className="border-b border-zinc-200 p-4 dark:border-zinc-800">
        <Link href="/dashboard" className="text-sm font-semibold text-zinc-900 dark:text-zinc-50">
          Agent Commerce SDK
        </Link>
        {user && (
          <div className="mt-1.5 space-y-1">
            <p className="truncate text-xs text-zinc-500">{user.email}</p>
            <span
              className={`inline-flex rounded-full border px-1.5 py-0.5 text-[10px] font-semibold uppercase tracking-wide ${
                isAdmin
                  ? "border-zinc-300 bg-zinc-100 text-zinc-700 dark:border-zinc-700 dark:bg-zinc-800 dark:text-zinc-300"
                  : "border-blue-200 bg-blue-50 text-blue-700 dark:border-blue-900 dark:bg-blue-950/50 dark:text-blue-300"
              }`}
            >
              {isAdmin ? "Admin" : "Customer"}
            </span>
          </div>
        )}
      </div>

      {isAdmin && (
      <div className="border-b border-zinc-200 p-4 dark:border-zinc-800">
        <label className="field-label" htmlFor="merchant-select">
          Merchant
        </label>
        {loading ? (
          <p className="text-xs text-zinc-500">Loading...</p>
        ) : merchants.length === 0 ? (
          <Link href="/onboarding" className="text-xs font-medium text-blue-600 dark:text-blue-400">
            Connect your first merchant
          </Link>
        ) : (
          <select
            id="merchant-select"
            className="field-input text-xs"
            value={selectedId ?? ""}
            onChange={(e) => selectMerchant(e.target.value)}
          >
            {merchants.map((m) => (
              <option key={m.id} value={m.id}>
                {m.name}
              </option>
            ))}
          </select>
        )}
        <Link
          href="/onboarding"
          className="field-hint block text-blue-600 hover:underline dark:text-blue-400"
        >
          + Onboard another merchant
        </Link>
      </div>
      )}

      <nav className="flex-1 space-y-1 overflow-y-auto p-3">
        {navItems.map((item) => {
          const active =
            item.href === "/dashboard"
              ? pathname === "/dashboard"
              : pathname?.startsWith(item.href);
          return (
            <Link
              key={item.href}
              href={item.href}
              className={active ? "nav-link-active" : "nav-link"}
            >
              {item.label}
            </Link>
          );
        })}
      </nav>

      <div className="border-t border-zinc-200 p-3 dark:border-zinc-800">
        <button onClick={onLogout} className="btn-secondary w-full">
          Log out
        </button>
      </div>
    </aside>
  );
}
