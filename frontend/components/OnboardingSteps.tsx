const STEPS = [
  "Connect Shopify",
  "Approve scopes",
  "Initial synchronization",
  "Connect Razorpay",
  "Configure agent policy",
  "Enable MCP",
];

export function OnboardingSteps({ current }: { current: number }) {
  return (
    <ol className="flex flex-wrap gap-2">
      {STEPS.map((label, idx) => {
        const step = idx + 1;
        const state =
          step < current ? "done" : step === current ? "current" : "todo";
        return (
          <li
            key={label}
            className={
              "flex items-center gap-2 rounded-full border px-3 py-1 text-xs font-medium " +
              (state === "done"
                ? "border-green-300 bg-green-50 text-green-800 dark:border-green-900 dark:bg-green-950 dark:text-green-300"
                : state === "current"
                  ? "border-zinc-900 bg-zinc-900 text-white dark:border-zinc-100 dark:bg-zinc-100 dark:text-zinc-900"
                  : "border-zinc-200 text-zinc-400 dark:border-zinc-800 dark:text-zinc-600")
            }
          >
            <span>{step}.</span>
            <span>{label}</span>
          </li>
        );
      })}
    </ol>
  );
}
