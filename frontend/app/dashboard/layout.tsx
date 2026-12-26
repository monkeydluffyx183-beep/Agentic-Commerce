import { RequireAuth } from "@/components/RequireAuth";
import { DashboardNav } from "@/components/DashboardNav";
import { MerchantProvider } from "@/lib/merchant-context";

export default function DashboardLayout({
  children,
}: {
  children: React.ReactNode;
}) {
  return (
    <RequireAuth>
      <MerchantProvider>
        <div className="flex flex-1">
          <DashboardNav />
          <main className="flex-1 overflow-y-auto bg-zinc-50 p-6 dark:bg-zinc-950">
            {children}
          </main>
        </div>
      </MerchantProvider>
    </RequireAuth>
  );
}
