/**
 * Money must always render with its currency, and we must never assume INR
 * silently — always use whatever currency string the API actually returned.
 */
export function formatMoney(
  amount: number | string | null | undefined,
  currency?: string | null
): string {
  if (amount === null || amount === undefined || amount === "") return "—";
  const value = typeof amount === "string" ? Number(amount) : amount;
  if (Number.isNaN(value)) return String(amount);

  if (!currency) {
    // No currency field present in the response at all -- do not guess one.
    return value.toLocaleString();
  }

  const upper = currency.toUpperCase();
  if (upper === "INR") {
    return `₹${value.toLocaleString("en-IN")}`;
  }
  return `${value.toLocaleString()} ${upper}`;
}

export function formatDate(value: string | null | undefined): string {
  if (!value) return "—";
  const date = new Date(value);
  if (Number.isNaN(date.getTime())) return value;
  return date.toLocaleString();
}

export function formatBool(value: boolean | null | undefined): string {
  if (value === null || value === undefined) return "—";
  return value ? "Yes" : "No";
}

/** Turns SCREAMING_SNAKE_CASE identifiers (statuses, action names) into
 * "Screaming Snake Case" for display. */
export function humanize(value: string | null | undefined): string {
  if (!value) return "—";
  return value
    .toLowerCase()
    .split(/[_\s]+/)
    .map((word) => word.charAt(0).toUpperCase() + word.slice(1))
    .join(" ");
}
