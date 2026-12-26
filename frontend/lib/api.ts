import { API_BASE_URL } from "./config";

// Uniform error shape per docs/API_CONTRACT.md:
// {"error": code, "message": ..., ...context}
export class ApiError extends Error {
  status: number;
  code: string;
  context: Record<string, unknown>;

  constructor(
    status: number,
    code: string,
    message: string,
    context: Record<string, unknown> = {}
  ) {
    super(message);
    this.name = "ApiError";
    this.status = status;
    this.code = code;
    this.context = context;
  }

  /** True for the 409 "approval invalidated" case (prompt.md §30). */
  get isApprovalInvalidated(): boolean {
    return this.status === 409 && this.code === "approval_invalidated";
  }
}

interface RequestOptions extends Omit<RequestInit, "body"> {
  body?: unknown;
}

/**
 * Shared fetch wrapper for every dashboard call.
 * - Always sends credentials: 'include' so the acs_session cookie rides along.
 * - Parses the uniform {error, message, ...context} error body and throws an
 *   ApiError carrying the exact backend message so pages can display it
 *   verbatim (never construct approval-invalidated / policy-denial text
 *   client-side).
 */
export async function apiFetch<T>(
  path: string,
  options: RequestOptions = {}
): Promise<T> {
  const { body, headers, ...rest } = options;

  const init: RequestInit = {
    ...rest,
    credentials: "include",
    headers: {
      ...(body !== undefined ? { "Content-Type": "application/json" } : {}),
      ...(headers || {}),
    },
    ...(body !== undefined ? { body: JSON.stringify(body) } : {}),
  };

  let response: Response;
  try {
    response = await fetch(`${API_BASE_URL}${path}`, init);
  } catch (err) {
    throw new ApiError(
      0,
      "network_error",
      "Could not reach the server. Is the backend running?",
      { cause: String(err) }
    );
  }

  if (response.status === 204) {
    return undefined as T;
  }

  const text = await response.text();
  let parsed: unknown = undefined;
  if (text) {
    try {
      parsed = JSON.parse(text);
    } catch {
      parsed = undefined;
    }
  }

  if (!response.ok) {
    if (
      parsed &&
      typeof parsed === "object" &&
      "message" in (parsed as Record<string, unknown>)
    ) {
      const obj = parsed as Record<string, unknown>;
      const { error, message, ...context } = obj;
      throw new ApiError(
        response.status,
        typeof error === "string" ? error : "unknown_error",
        typeof message === "string" ? message : "Request failed",
        context
      );
    }
    throw new ApiError(
      response.status,
      "unknown_error",
      text || `Request failed with status ${response.status}`
    );
  }

  return parsed as T;
}

export const api = {
  get: <T>(path: string) => apiFetch<T>(path, { method: "GET" }),
  post: <T>(path: string, body?: unknown) =>
    apiFetch<T>(path, { method: "POST", body }),
  put: <T>(path: string, body?: unknown) =>
    apiFetch<T>(path, { method: "PUT", body }),
  patch: <T>(path: string, body?: unknown) =>
    apiFetch<T>(path, { method: "PATCH", body }),
  delete: <T>(path: string) => apiFetch<T>(path, { method: "DELETE" }),
};
