// Base URL of the FastAPI backend. Configurable so the same build can point
// at any environment; defaults to the local dev server per the task spec.
export const API_BASE_URL =
  process.env.NEXT_PUBLIC_API_BASE_URL || "http://localhost:8000";

export const MCP_ENDPOINT_URL = `${API_BASE_URL}/mcp`;
