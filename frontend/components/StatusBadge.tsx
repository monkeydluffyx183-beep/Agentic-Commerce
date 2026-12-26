const TONE_CLASSES: Record<string, string> = {
  green:
    "bg-green-100 text-green-800 dark:bg-green-950 dark:text-green-300 border-green-200 dark:border-green-900",
  red: "bg-red-100 text-red-800 dark:bg-red-950 dark:text-red-300 border-red-200 dark:border-red-900",
  yellow:
    "bg-yellow-100 text-yellow-800 dark:bg-yellow-950 dark:text-yellow-300 border-yellow-200 dark:border-yellow-900",
  zinc:
    "bg-zinc-100 text-zinc-700 dark:bg-zinc-800 dark:text-zinc-300 border-zinc-200 dark:border-zinc-700",
};

type Tone = keyof typeof TONE_CLASSES;

const STATUS_TONE: Record<string, Tone> = {
  connected: "green",
  active: "green",
  allow: "green",
  allowed: "green",
  captured: "green",
  paid: "green",
  approved: "green",
  confirmed: "green",
  synced: "green",
  disconnected: "zinc",
  not_connected: "zinc",
  pending: "yellow",
  awaiting_approval: "yellow",
  payment_pending: "yellow",
  requires_approval: "yellow",
  draft: "yellow",
  admin_approved: "yellow",
  open: "yellow",
  in_progress: "yellow",
  resolved: "green",
  closed: "zinc",
  created: "zinc",
  denied: "red",
  deny: "red",
  rejected: "red",
  failed: "red",
  payment_failed: "red",
  cancelled: "red",
  canceled: "red",
  expired: "red",
  revoked: "red",
  reversed: "red",
  unknown: "zinc",
};

export function StatusBadge({ status }: { status: string | null | undefined }) {
  if (!status) {
    return (
      <span className={`inline-flex items-center rounded-full border px-2.5 py-0.5 text-xs font-medium ${TONE_CLASSES.zinc}`}>
        —
      </span>
    );
  }
  const key = status.toLowerCase();
  const tone = STATUS_TONE[key] ?? "zinc";
  return (
    <span
      className={`inline-flex items-center rounded-full border px-2.5 py-0.5 text-xs font-medium ${TONE_CLASSES[tone]}`}
    >
      {status.replace(/_/g, " ")}
    </span>
  );
}
