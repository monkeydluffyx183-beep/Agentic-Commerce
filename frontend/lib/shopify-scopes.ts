// Mirrors the SHOPIFY_SCOPES default in .env.example / sdk/agent_commerce/config.py.
// The actual scopes requested are whatever the running backend has configured
// via the SHOPIFY_SCOPES env var -- this list is the documented default shown
// during onboarding step 2 ("Approve scopes") so the merchant knows what
// they're granting. It is not fetched from an API endpoint because the
// contract does not expose one for it.
export const SHOPIFY_SCOPES: { scope: string; description: string }[] = [
  { scope: "read_products", description: "Read product catalog, variants, and pricing" },
  { scope: "read_inventory", description: "Read inventory levels" },
  { scope: "read_orders", description: "Read order status and history" },
  { scope: "write_draft_orders", description: "Create draft orders used as our checkout vehicle" },
  { scope: "read_customers", description: "Read customer information where permitted" },
];
