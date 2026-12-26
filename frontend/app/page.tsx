import Link from "next/link";

export default function Home() {
  return (
    <div className="flex flex-1 items-center justify-center bg-zinc-50 dark:bg-zinc-950">
      <div className="w-full max-w-lg space-y-6 p-8 text-center">
        <h1 className="text-3xl font-semibold text-zinc-900 dark:text-zinc-50">
          Agent Commerce SDK
        </h1>
        <p className="text-zinc-600 dark:text-zinc-400">
          Merchant control plane connecting Shopify, Razorpay, and AI agents
          under explicit policy and audit.
        </p>
        <div className="flex justify-center gap-4">
          <Link href="/login" className="btn-primary">
            Log in
          </Link>
          <Link href="/register" className="btn-secondary">
            Create account
          </Link>
        </div>
      </div>
    </div>
  );
}
