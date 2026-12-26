"use client";

import Link from "next/link";
import { useMerchant } from "@/lib/merchant-context";
import { StatusBadge } from "@/components/StatusBadge";
import { formatDate } from "@/lib/format";
import { MCP_ENDPOINT_URL } from "@/lib/config";
import { useAuth } from "@/lib/auth-context";

export default function OverviewPage() {
  const { selected, loading: merchantsLoading, merchants } = useMerchant();
  const { user } = useAuth();

  // A customer has no merchant of their own, so the store-operator overview
  // below would show only empty state and links they are 403'd from. Point them
  // at what they can actually do instead.
  if (user && user.role !== "admin") {
    return (
      <div className="card max-w-lg">
        <h2 className="text-lg font-medium">Welcome{user.display_name ? `, ${user.display_name}` : ""}</h2>
        <p className="mt-2 text-sm text-zinc-600 dark:text-zinc-400">
          Chat with your shopping agent to find and buy products. Purchases above
          your approval threshold will wait for you to approve them.
        </p>
        <div className="mt-4 flex gap-3">
          <Link href="/dashboard/chat" className="btn-primary">
            Start chatting
          </Link>
          <Link href="/dashboard/approvals" className="btn-secondary">
            My approvals
          </Link>
        </div>
      </div>
    );
  }

  if (merchantsLoading) {
    return <p className="text-sm text-zinc-500">Loading...</p>;
  }

  if (merchants.length === 0) {
    return (
      <div className="card max-w-lg">
        <h2 className="text-lg font-medium">No merchant connected yet</h2>
        <p className="mt-2 text-sm text-zinc-600 dark:text-zinc-400">
          Connect your Shopify store and Razorpay account to get started.
        </p>
        <Link href="/onboarding" className="btn-primary mt-4 inline-block">
          Start onboarding
        </Link>
      </div>
    );
  }

  return (
    <div className="space-y-6">
      <div>
        <h1 className="text-2xl font-semibold text-zinc-900 dark:text-zinc-50">
          Overview
        </h1>
        <p className="mt-1 text-sm text-zinc-500">
          {selected?.name ?? "Select a merchant"}
        </p>
      </div>

      <div className="grid grid-cols-1 gap-4 sm:grid-cols-2 lg:grid-cols-3">
        <SummaryCard
          title="Shopify"
          status={selected?.shopify.connected ? "connected" : "not_connected"}
          detail={selected?.shopify.shop_domain ?? "Not connected"}
          href="/dashboard/shopify"
        />
        <SummaryCard
          title="Razorpay"
          status={selected?.razorpay.connected ? "connected" : "not_connected"}
          detail={selected?.razorpay.key_id ?? "Not connected"}
          href="/dashboard/razorpay"
        />
        <SummaryCard
          title="MCP"
          status="active"
          detail={MCP_ENDPOINT_URL}
          href="/dashboard/mcp"
        />
      </div>

      <div className="card">
        <h2 className="text-sm font-medium text-zinc-500">Merchant status</h2>
        <dl className="mt-3 grid grid-cols-2 gap-4 text-sm sm:grid-cols-4">
          <div>
            <dt className="text-zinc-500">Status</dt>
            <dd>
              <StatusBadge status={selected?.status} />
            </dd>
          </div>
          <div>
            <dt className="text-zinc-500">Last synced</dt>
            <dd className="text-zinc-900 dark:text-zinc-100">
              {formatDate(selected?.last_synced_at)}
            </dd>
          </div>
          <div>
            <dt className="text-zinc-500">Shopify connected</dt>
            <dd className="text-zinc-900 dark:text-zinc-100">
              {formatDate(selected?.shopify.connected_at)}
            </dd>
          </div>
          <div>
            <dt className="text-zinc-500">Razorpay connected</dt>
            <dd className="text-zinc-900 dark:text-zinc-100">
              {formatDate(selected?.razorpay.connected_at)}
            </dd>
          </div>
        </dl>
      </div>

      <div className="grid grid-cols-1 gap-4 sm:grid-cols-2">
        <Link href="/dashboard/approvals" className="card hover:border-zinc-400 dark:hover:border-zinc-600">
          <h3 className="font-medium">Pending approvals</h3>
          <p className="mt-1 text-sm text-zinc-500">
            Review purchases awaiting your decision.
          </p>
        </Link>
        <Link href="/dashboard/transactions" className="card hover:border-zinc-400 dark:hover:border-zinc-600">
          <h3 className="font-medium">Transactions</h3>
          <p className="mt-1 text-sm text-zinc-500">
            View checkout/order lifecycle and audit trail.
          </p>
        </Link>
      </div>
    </div>
  );
}

function SummaryCard({
  title,
  status,
  detail,
  href,
}: {
  title: string;
  status: string;
  detail: string;
  href: string;
}) {
  return (
    <Link href={href} className="card block hover:border-zinc-400 dark:hover:border-zinc-600">
      <div className="flex items-center justify-between">
        <h3 className="font-medium">{title}</h3>
        <StatusBadge status={status} />
      </div>
      <p className="mt-2 truncate text-sm text-zinc-500">{detail}</p>
    </Link>
  );
}
