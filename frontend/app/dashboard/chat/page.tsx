"use client";

import { FormEvent, KeyboardEvent, useCallback, useEffect, useRef, useState } from "react";
import Link from "next/link";
import { api, ApiError } from "@/lib/api";
import { ErrorBanner } from "@/components/ErrorBanner";
import { ProductRail, type ProductData } from "@/components/ProductCard";
import { Markdown } from "@/components/Markdown";
import {
  CartSummary,
  CheckoutSummary,
  PaymentSummary,
  type CartData,
  type CheckoutData,
} from "@/components/CartPanel";
import { Agent } from "@/lib/types";
import { openRazorpayCheckout } from "@/lib/razorpay";
import { useAuth } from "@/lib/auth-context";

/**
 * Shoppable chat: the real Ollama qwen2.5:7b agent (prompt.md §59) with the
 * commerce surface rendered inline.
 *
 * Two design rules drive this screen:
 *
 * 1. Structured output beats prose. When a tool returns products, a cart, a
 *    checkout, or a payment, we render the real object as a card — not the
 *    model's paraphrase of it. The model's own words are kept as a short note
 *    above the cards. This also removes a whole class of hallucination risk:
 *    prices and availability shown to you are the backend's, not the LLM's.
 *
 * 2. Buttons call tools directly, not the LLM. "Add to cart" posts to
 *    /api/chat/{id}/action, which runs the same `execute_tool` choke point the
 *    agent uses — so scope checks, ownership, policy, idempotency and audit all
 *    still apply. A button cannot buy something the agent would have needed
 *    approval for.
 */

interface ChatStep {
  step_number: number;
  tool_name: string | null;
  tool_input: Record<string, unknown> | null;
  tool_output: Record<string, unknown> | null;
  error: string | null;
  duration_ms: number;
}

interface ChatResponse {
  final_response: string;
  stopped_reason: string;
  steps: ChatStep[];
  conversation: Record<string, unknown>[];
  conversation_id: string;
  agent: { id: string; name: string };
  merchant_id: string;
  model: string;
}

interface ConversationSummary {
  id: string;
  updated_at: string;
  preview: string;
}

interface ConfirmPaymentResponse {
  reconciliation: { status?: string; new_status?: string; reason?: string };
  payment: {
    payment_id: string;
    status: string;
    razorpay_payment_id?: string | null;
    razorpay_order_id?: string | null;
    failure_reason?: string | null;
  };
  checkout: { checkout_id: string; status: string };
}

interface ActionResponse {
  tool: string;
  result: Record<string, unknown>;
  // Transcript with this tool call appended, so the agent can see button
  // actions on the next turn ("what's in my cart?" needs the cart id).
  conversation: Record<string, unknown>[];
  conversation_id: string | null;
}

/** One rich artifact extracted from a tool result. */
type Artifact =
  | { kind: "products"; products: ProductData[] }
  | { kind: "cart"; cart: CartData }
  | { kind: "checkout"; checkout: CheckoutData }
  | { kind: "payment"; payment: Record<string, unknown> };

interface Turn {
  role: "user" | "assistant" | "system";
  text?: string;
  steps?: ChatStep[];
  artifacts?: Artifact[];
  stoppedReason?: string;
}

/** Starter prompts, per agent kind. A merchant-companion agent has none of
 *  the shopping tools, so offering it "add to cart" prompts would send it
 *  straight into a scope error. Each prompt below maps to a tool that kind
 *  of agent can actually call. */
const SHOPPER_SUGGESTIONS = [
  { label: "Show me what you have", hint: "search_catalog" },
  { label: "Find something under ₹2,000", hint: "filtered search" },
  { label: "What's in my cart?", hint: "get_active_cart" },
];

const COMPANION_SUGGESTIONS = [
  { label: "How is my store performing?", hint: "get_growth_insights" },
  { label: "Who are my most loyal customers?", hint: "get_customer_segments" },
  { label: "Propose a loyalty discount campaign", hint: "propose_campaign" },
];

const SUPPORT_SUGGESTIONS = [
  { label: "Where is my order?", hint: "support_ask" },
  { label: "My payment failed at checkout", hint: "support_ask" },
  { label: "How do I return an item?", hint: "support_ask" },
  { label: "Show my support tickets", hint: "list_support_tickets" },
];

export default function ChatPage() {
  const [agents, setAgents] = useState<Agent[]>([]);
  const [agentId, setAgentId] = useState("");
  const [turns, setTurns] = useState<Turn[]>([]);
  const [input, setInput] = useState("");
  const [conversation, setConversation] = useState<Record<string, unknown>[]>([]);
  const [error, setError] = useState<string | null>(null);
  const [sending, setSending] = useState(false);
  const [acting, setActing] = useState(false);
  const [model, setModel] = useState<string | null>(null);
  const [provider, setProvider] = useState<"ollama" | "groq">("ollama");
  const [elapsed, setElapsed] = useState(0);
  const [cartId, setCartId] = useState<string | null>(null);
  const [conversationId, setConversationId] = useState<string | null>(null);
  const [pastConversations, setPastConversations] = useState<ConversationSummary[]>([]);
  const [showResume, setShowResume] = useState(false);
  const { user } = useAuth();

  const endRef = useRef<HTMLDivElement>(null);
  const textareaRef = useRef<HTMLTextAreaElement>(null);

  useEffect(() => {
    api
      .get<Agent[]>("/api/agents")
      .then((list) => {
        setAgents(list);
        if (list.length > 0) setAgentId(list[0].id);
      })
      .catch((err) =>
        setError(err instanceof ApiError ? err.message : "Failed to load agents")
      );
  }, []);

  const loadPastConversations = useCallback(async (forAgentId: string) => {
    if (!forAgentId) {
      setPastConversations([]);
      return;
    }
    try {
      const list = await api.get<ConversationSummary[]>(
        `/api/chat/${forAgentId}/conversations`
      );
      setPastConversations(list);
    } catch {
      setPastConversations([]);
    }
  }, []);

  useEffect(() => {
    loadPastConversations(agentId);
  }, [agentId, loadPastConversations]);

  useEffect(() => {
    endRef.current?.scrollIntoView({ behavior: "smooth", block: "end" });
  }, [turns, sending, acting]);

  // Real qwen2.5:7b turns run 10-60s; a live counter distinguishes "working"
  // from "stalled" without inventing fake progress.
  useEffect(() => {
    if (!sending) return;
    setElapsed(0);
    const started = Date.now();
    const id = setInterval(() => setElapsed(Math.round((Date.now() - started) / 1000)), 1000);
    return () => clearInterval(id);
  }, [sending]);

  /** Pull renderable objects out of the turn's real tool outputs. */
  const collectArtifacts = useCallback((steps: ChatStep[]): Artifact[] => {
    const out: Artifact[] = [];
    for (const s of steps) {
      const r = s.tool_output;
      if (!r || s.error) continue;

      if (Array.isArray(r.products) && r.products.length > 0) {
        out.push({ kind: "products", products: r.products as ProductData[] });
      } else if (r.product_id && r.title) {
        out.push({ kind: "products", products: [r as unknown as ProductData] });
      }
      if (r.cart_id && Array.isArray(r.items)) {
        out.push({ kind: "cart", cart: r as unknown as CartData });
      }
      if (r.checkout_id && r.total_amount) {
        out.push({ kind: "checkout", checkout: r as unknown as CheckoutData });
      }
      if (r.payment_id && r.razorpay_order_id) {
        out.push({ kind: "payment", payment: r });
      }
    }
    return out;
  }, []);

  /** Track the newest cart id so "Create checkout" knows what to act on. */
  const rememberCart = useCallback((artifacts: Artifact[]) => {
    for (const a of artifacts) {
      if (a.kind === "cart") setCartId(a.cart.cart_id);
    }
  }, []);

  /**
   * Re-read one checkout and update its card in place, without adding a turn.
   *
   * Why this exists: a checkout card is rendered from the tool output that
   * created it. Approving happens on a different page, so nothing ever told
   * the chat the decision landed -- the card kept offering "Request approval"
   * forever and the Razorpay step was unreachable. This silently re-fetches
   * and swaps the artifact, so the card reflects the checkout's real current
   * status (and its real next_step) instead of a frozen snapshot.
   */
  const refreshCheckoutArtifact = useCallback(
    async (checkoutId: string) => {
      if (!agentId) return;
      try {
        const res = await api.post<ActionResponse>(`/api/chat/${agentId}/action`, {
          tool: "get_checkout",
          arguments: { checkout_id: checkoutId },
          // Deliberately no conversation/conversation_id: a status poll is not
          // a user action and must not pollute the agent's transcript.
        });
        const fresh = res.result as unknown as CheckoutData;
        if (!fresh?.checkout_id) return;
        setTurns((prev) =>
          prev.map((turn) => {
            if (!turn.artifacts?.length) return turn;
            let changed = false;
            const artifacts = turn.artifacts.map((a) => {
              if (a.kind === "checkout" && a.checkout.checkout_id === checkoutId) {
                changed = true;
                return { ...a, checkout: fresh };
              }
              return a;
            });
            return changed ? { ...turn, artifacts } : turn;
          })
        );
      } catch {
        // A failed poll is not worth an error banner -- the manual
        // "Check approval" button remains available.
      }
    },
    [agentId]
  );

  /**
   * While any visible checkout is waiting on approval, poll it so the card
   * flips to "Pay with Razorpay" on its own once you approve in the other
   * tab. Stops as soon as nothing is awaiting a decision.
   */
  // Poll only checkouts with an approval actually pending a human decision.
  // Keying this off next_step alone also matched checkouts whose approval had
  // never been requested, so it spun uselessly against a card that needed a
  // button press rather than a decision (four get_checkout calls in 30s, all
  // returning the same unchanged state).
  const awaitingCheckoutIds = turns
    .flatMap((t) => t.artifacts ?? [])
    .filter(
      (a): a is Extract<Artifact, { kind: "checkout" }> =>
        a.kind === "checkout" && Boolean(a.checkout.pending_approval_id)
    )
    .map((a) => a.checkout.checkout_id);
  const awaitingKey = awaitingCheckoutIds.join(",");

  useEffect(() => {
    if (!awaitingKey) return;
    const ids = awaitingKey.split(",");
    const id = setInterval(() => {
      ids.forEach((checkoutId) => refreshCheckoutArtifact(checkoutId));
    }, 4000);
    return () => clearInterval(id);
  }, [awaitingKey, refreshCheckoutArtifact]);

  const send = useCallback(
    async (text: string) => {
      if (!text.trim() || !agentId || sending) return;
      setSending(true);
      setError(null);
      setInput("");
      if (textareaRef.current) textareaRef.current.style.height = "auto";
      setTurns((t) => [...t, { role: "user", text }]);

      try {
        const res = await api.post<ChatResponse>(`/api/chat/${agentId}`, {
          message: text,
          conversation,
          conversation_id: conversationId,
          provider,
        });
        setConversation(res.conversation);
        setConversationId(res.conversation_id);
        setModel(res.model);
        const artifacts = collectArtifacts(res.steps);
        rememberCart(artifacts);
        setTurns((t) => [
          ...t,
          {
            role: "assistant",
            text: res.final_response,
            steps: res.steps,
            artifacts,
            stoppedReason: res.stopped_reason,
          },
        ]);
        loadPastConversations(agentId);
      } catch (err) {
        setError(err instanceof ApiError ? err.message : "Chat request failed");
      } finally {
        setSending(false);
      }
    },
    [agentId, conversation, conversationId, sending, collectArtifacts, rememberCart, provider, loadPastConversations]
  );

  /** Direct tool call from a button. Never routed through the LLM. */
  const act = useCallback(
    async (tool: string, args: Record<string, unknown>, label: string) => {
      if (!agentId || acting) return;
      setActing(true);
      setError(null);
      setTurns((t) => [...t, { role: "system", text: label }]);
      try {
        const res = await api.post<ActionResponse>(`/api/chat/${agentId}/action`, {
          tool,
          arguments: args,
          conversation,
          conversation_id: conversationId,
        });
        // Keep the transcript in sync so the next chat turn knows what the
        // buttons already did.
        if (res.conversation) setConversation(res.conversation);
        if (res.conversation_id) setConversationId(res.conversation_id);
        const step: ChatStep = {
          step_number: 0,
          tool_name: res.tool,
          tool_input: args,
          tool_output: res.result,
          error: null,
          duration_ms: 0,
        };
        const artifacts = collectArtifacts([step]);
        rememberCart(artifacts);
        setTurns((t) => [...t, { role: "assistant", steps: [step], artifacts }]);
      } catch (err) {
        const msg = err instanceof ApiError ? err.message : "Action failed";
        setError(msg);
        setTurns((t) => [
          ...t,
          {
            role: "assistant",
            steps: [
              {
                step_number: 0,
                tool_name: tool,
                tool_input: args,
                tool_output: null,
                error: msg,
                duration_ms: 0,
              },
            ],
          },
        ]);
      } finally {
        setActing(false);
      }
    },
    [agentId, acting, conversation, conversationId, collectArtifacts, rememberCart]
  );

  /**
   * Pay for an approved checkout.
   *
   * Three steps, and the split matters: `complete_checkout` creates the real
   * Razorpay order server-side (the LLM never sees or sets the amount), the
   * browser sheet collects the card, and the confirm call re-reads the true
   * status from Razorpay. The UI never marks anything paid on its own -- what
   * it shows comes back from the backend after reconciliation.
   */
  const payWithRazorpay = useCallback(
    async (checkoutId: string) => {
      if (!agentId || acting) return;
      setActing(true);
      setError(null);
      setTurns((t) => [...t, { role: "system", text: "Creating Razorpay order" }]);

      try {
        // 1. Server-side order creation (idempotent per attempt).
        const res = await api.post<ActionResponse>(`/api/chat/${agentId}/action`, {
          tool: "complete_checkout",
          arguments: { checkout_id: checkoutId },
          conversation,
          conversation_id: conversationId,
        });
        if (res.conversation) setConversation(res.conversation);
        if (res.conversation_id) setConversationId(res.conversation_id);

        const r = res.result as Record<string, unknown>;
        const orderId = r.razorpay_order_id as string | undefined;
        const keyId = r.razorpay_key_id as string | undefined;
        if (!orderId || !keyId) {
          throw new Error("Razorpay order was not created — is Razorpay configured?");
        }

        const step: ChatStep = {
          step_number: 0,
          tool_name: "complete_checkout",
          tool_input: { checkout_id: checkoutId },
          tool_output: r,
          error: null,
          duration_ms: 0,
        };
        setTurns((t) => [...t, { role: "assistant", steps: [step], artifacts: collectArtifacts([step]) }]);

        // 2. The real Razorpay test-mode payment sheet.
        setTurns((t) => [...t, { role: "system", text: "Opening Razorpay checkout…" }]);
        const success = await openRazorpayCheckout({
          keyId,
          orderId,
          amount: String(r.amount ?? "0"),
          currency: String(r.currency ?? "INR"),
          customerEmail: user?.email,
          customerName: user?.display_name ?? null,
        });

        if (!success) {
          setTurns((t) => [
            ...t,
            { role: "system", text: "Payment cancelled — the checkout is still awaiting payment." },
          ]);
          return;
        }

        // 3. Signature-verified confirm, then reconciliation from live Razorpay state.
        setTurns((t) => [...t, { role: "system", text: "Verifying payment with Razorpay…" }]);
        const confirmed = await api.post<ConfirmPaymentResponse>(
          `/api/chat/${agentId}/confirm-payment`,
          { checkout_id: checkoutId, ...success }
        );

        const paid = confirmed.payment.status === "CAPTURED";
        setTurns((t) => [
          ...t,
          {
            role: "assistant",
            artifacts: [{ kind: "payment", payment: confirmed.payment as Record<string, unknown> }],
            text: paid
              ? "Payment captured. Your order is confirmed."
              : `Payment status is ${confirmed.payment.status.toLowerCase()}.${
                  confirmed.payment.failure_reason ? ` ${confirmed.payment.failure_reason}` : ""
                }`,
          },
        ]);
      } catch (err) {
        const msg = err instanceof ApiError ? err.message : (err as Error)?.message ?? "Payment failed";
        setError(msg);
        setTurns((t) => [...t, { role: "system", text: `Payment did not complete: ${msg}` }]);
      } finally {
        setActing(false);
      }
    },
    [agentId, acting, conversation, conversationId, collectArtifacts, user]
  );

  const addToCart = (variantId: string) =>
    cartId
      ? act("add_to_cart", { cart_id: cartId, lines: [{ variant_id: variantId, quantity: 1 }] }, "Add to cart")
      : act("create_cart", { lines: [{ variant_id: variantId, quantity: 1 }] }, "Add to cart");

  const buyNow = async (variantId: string) =>
    act("create_cart", { lines: [{ variant_id: variantId, quantity: 1 }] }, "Buy now — creating cart");

  const busy = sending || acting;

  function onSubmit(e: FormEvent) {
    e.preventDefault();
    send(input);
  }

  function onKeyDown(e: KeyboardEvent<HTMLTextAreaElement>) {
    if (e.key === "Enter" && !e.shiftKey) {
      e.preventDefault();
      send(input);
    }
  }

  function autoGrow(el: HTMLTextAreaElement) {
    el.style.height = "auto";
    el.style.height = `${Math.min(el.scrollHeight, 160)}px`;
  }

  function reset() {
    setTurns([]);
    setConversation([]);
    setConversationId(null);
    setCartId(null);
    setError(null);
    setShowResume(false);
  }

  /** Rebuilds the visible turn list from a persisted message array so a
   * resumed conversation reads like it never left -- user/assistant text
   * turns render normally; tool_calls/tool-role pairs are folded into the
   * following assistant turn's steps the same shape run_agent_turn produces
   * live, so ToolCall/artifact rendering needs no special resumed-vs-live
   * branch. */
  function turnsFromMessages(messages: Record<string, unknown>[]): Turn[] {
    const out: Turn[] = [];
    let pendingSteps: ChatStep[] = [];
    for (const m of messages) {
      const role = m.role as string | undefined;
      if (role === "system") continue;
      if (role === "user") {
        if (pendingSteps.length) {
          out.push({ role: "assistant", steps: pendingSteps, artifacts: collectArtifacts(pendingSteps) });
          pendingSteps = [];
        }
        out.push({ role: "user", text: String(m.content ?? "") });
      } else if (role === "assistant") {
        const toolCalls = m.tool_calls as Array<{ function?: { name?: string; arguments?: unknown } }> | undefined;
        if (Array.isArray(toolCalls) && toolCalls.length) {
          for (const tc of toolCalls) {
            pendingSteps.push({
              step_number: pendingSteps.length,
              tool_name: tc.function?.name ?? null,
              tool_input: (tc.function?.arguments as Record<string, unknown>) ?? null,
              tool_output: null,
              error: null,
              duration_ms: 0,
            });
          }
        } else {
          const text = typeof m.content === "string" ? m.content : "";
          const artifacts = collectArtifacts(pendingSteps);
          if (pendingSteps.length || text) {
            out.push({ role: "assistant", text: text || undefined, steps: pendingSteps.length ? pendingSteps : undefined, artifacts });
          }
          pendingSteps = [];
        }
      } else if (role === "tool") {
        const last = pendingSteps[pendingSteps.length - 1];
        if (last && last.tool_output === null) {
          try {
            last.tool_output = JSON.parse(String(m.content ?? "{}"));
          } catch {
            last.tool_output = null;
          }
        }
      }
    }
    if (pendingSteps.length) {
      out.push({ role: "assistant", steps: pendingSteps, artifacts: collectArtifacts(pendingSteps) });
    }
    return out;
  }

  async function resumeConversation(id: string) {
    setError(null);
    setShowResume(false);
    try {
      const detail = await api.get<{ id: string; messages: Record<string, unknown>[] }>(
        `/api/chat/conversations/${id}`
      );
      setConversationId(detail.id);
      setConversation(detail.messages);
      setTurns(turnsFromMessages(detail.messages));
      setCartId(null);
    } catch (err) {
      setError(err instanceof ApiError ? err.message : "Failed to resume conversation");
    }
  }

  async function deleteConversation(id: string) {
    try {
      await api.delete(`/api/chat/conversations/${id}`);
      setPastConversations((list) => list.filter((c) => c.id !== id));
      if (conversationId === id) reset();
    } catch (err) {
      setError(err instanceof ApiError ? err.message : "Failed to delete conversation");
    }
  }

  const activeAgent = agents.find((a) => a.id === agentId);
  const isCompanion = activeAgent?.kind === "merchant_companion";
  const isSupport = activeAgent?.kind === "support";
  const suggestions = isSupport
    ? SUPPORT_SUGGESTIONS
    : isCompanion
      ? COMPANION_SUGGESTIONS
      : SHOPPER_SUGGESTIONS;

  return (
    <div className="mx-auto flex h-full max-w-3xl flex-col">
      <header className="flex items-start justify-between gap-6 border-b border-zinc-200 pb-4 dark:border-zinc-800">
        <div className="min-w-0">
          <h1 className="text-xl font-semibold tracking-tight text-zinc-900 dark:text-zinc-50">
            Agent console
          </h1>
          <p className="mt-1 flex flex-wrap items-center gap-x-2 gap-y-1 text-sm text-zinc-500 dark:text-zinc-400">
            <span className="inline-flex items-center gap-1.5">
              {model && (
                <span className="relative flex h-1.5 w-1.5">
                  <span className="absolute inline-flex h-full w-full rounded-full bg-green-500 opacity-60" />
                  <span className="relative inline-flex h-1.5 w-1.5 rounded-full bg-green-500" />
                </span>
              )}
              <span className="font-mono text-xs">{model ?? "qwen2.5:7b"}</span>
            </span>
            <span aria-hidden className="text-zinc-300 dark:text-zinc-700">·</span>
            <span>the model proposes, your policy decides</span>
          </p>
        </div>

        <div className="flex shrink-0 items-end gap-2">
          <div>
            <label className="field-label" htmlFor="agent">
              Acting as
            </label>
            <select
              id="agent"
              className="field-input w-48"
              value={agentId}
              onChange={(e) => {
                setAgentId(e.target.value);
                reset();
              }}
            >
              {agents.length === 0 && <option value="">No agents</option>}
              {agents.map((a) => (
                <option key={a.id} value={a.id}>
                  {a.name}
                </option>
              ))}
            </select>
          </div>
          <div>
            <label className="field-label" htmlFor="provider">
              Model
            </label>
            <select
              id="provider"
              className="field-input w-32"
              value={provider}
              onChange={(e) => setProvider(e.target.value as "ollama" | "groq")}
            >
              <option value="ollama">Ollama (local)</option>
              <option value="groq">Groq (cloud)</option>
            </select>
          </div>
          <div className="relative">
            <button
              className="btn-secondary"
              onClick={() => setShowResume((v) => !v)}
              disabled={!agentId}
            >
              History{pastConversations.length > 0 ? ` (${pastConversations.length})` : ""}
            </button>
            {showResume && (
              <div className="absolute right-0 z-10 mt-1 w-72 rounded-md border border-zinc-200 bg-white p-1.5 shadow-lg dark:border-zinc-700 dark:bg-zinc-900">
                {pastConversations.length === 0 ? (
                  <p className="px-2 py-1.5 text-xs text-zinc-500">No saved conversations yet.</p>
                ) : (
                  pastConversations.map((c) => (
                    <div
                      key={c.id}
                      className="flex items-center gap-1.5 rounded-md px-2 py-1.5 hover:bg-zinc-100 dark:hover:bg-zinc-800"
                    >
                      <button
                        className="flex-1 truncate text-left text-xs text-zinc-700 dark:text-zinc-300"
                        onClick={() => resumeConversation(c.id)}
                        title={c.preview}
                      >
                        {c.preview}
                      </button>
                      <button
                        className="shrink-0 text-xs text-red-500 hover:text-red-700 dark:text-red-400"
                        onClick={() => deleteConversation(c.id)}
                        aria-label="Delete conversation"
                      >
                        ✕
                      </button>
                    </div>
                  ))
                )}
              </div>
            )}
          </div>
          {turns.length > 0 && (
            <button className="btn-secondary" onClick={reset}>
              New chat
            </button>
          )}
        </div>
      </header>

      {error && (
        <div className="pt-4">
          <ErrorBanner message={error} />
        </div>
      )}

      <div className="flex-1 space-y-5 overflow-y-auto py-6">
        {agents.length === 0 ? (
          <EmptyState
            title="No agents yet"
            body="An agent needs an active grant before it can act — the grant's scopes and spending limits are what bound everything it does."
            action={
              <Link href="/dashboard/agents" className="btn-primary">
                Create an agent
              </Link>
            }
          />
        ) : turns.length === 0 ? (
          <div className="acs-rise space-y-4">
            <EmptyState
              title={
                isSupport
                  ? `Support with ${activeAgent?.name ?? "your agent"}`
                  : isCompanion
                    ? `Grow your store with ${activeAgent?.name ?? "your agent"}`
                    : `Shop with ${activeAgent?.name ?? "your agent"}`
              }
              body={
                isSupport
                  ? "Ask about an order, a payment, a return, or a product. Answers come from the store's support knowledge; anything sensitive is escalated to a human ticket — the assistant never promises refunds or moves money."
                  : isCompanion
                    ? "Ask about revenue, orders or customer segments — every number comes from your real Shopify data. It can draft a campaign, but only you can run it."
                    : "Ask for what you want. Products come back as cards you can add to a cart or buy — anything above your approval threshold stops and waits for you."
              }
            />
            <div className="space-y-2">
              <p className="chat-meta px-1">Suggested</p>
              {suggestions.map((s) => (
                <button key={s.label} onClick={() => send(s.label)} className="chat-suggestion">
                  <span>{s.label}</span>
                  <span className="shrink-0 font-mono text-[11px] text-zinc-400 dark:text-zinc-500">
                    {s.hint}
                  </span>
                </button>
              ))}
            </div>
          </div>
        ) : (
          turns.map((turn, i) => {
            if (turn.role === "user") {
              return (
                <div key={i} className="acs-rise flex justify-end">
                  <div className="chat-bubble-user max-w-[85%] whitespace-pre-wrap">{turn.text}</div>
                </div>
              );
            }
            if (turn.role === "system") {
              return (
                <p key={i} className="acs-rise chat-meta px-1">
                  {turn.text}
                </p>
              );
            }
            return (
              <div key={i} className="acs-rise space-y-2">
                {/* Tool-call audit rows stay outside the bubble: they describe
                    what happened, not what the agent said. */}
                {turn.steps?.some((s) => s.tool_name) && (
                  <div className="space-y-1.5">
                    {turn.steps
                      .filter((s) => s.tool_name)
                      .map((s, j) => (
                        <ToolCall key={`${s.step_number}-${j}`} step={s} />
                      ))}
                  </div>
                )}

                {/* One bubble containing the reply AND its artifacts, so a
                    product result reads as part of the message rather than a
                    detached panel below it. Artifacts widen the bubble, since
                    a rail of cards needs the room that prose does not. */}
                {(turn.text || turn.artifacts?.length) && (
                  <div
                    className={`chat-bubble-assistant ${
                      turn.artifacts?.length ? "w-full" : "max-w-[85%]"
                    }`}
                  >
                    {turn.text && <Markdown>{turn.text}</Markdown>}

                    {turn.artifacts?.map((a, j) => (
                      <div key={j}>
                        {(turn.text || j > 0) && <div className="chat-embed-divider" />}
                        {a.kind === "products" && (
                          <>
                            <div className="mb-2 flex items-baseline justify-between gap-2">
                              <p className="chat-meta">
                                {a.products.length}{" "}
                                {a.products.length === 1 ? "product" : "products"}
                              </p>
                              {a.products.length > 2 && (
                                <p className="text-[11px] text-zinc-400 dark:text-zinc-500">
                                  scroll for more →
                                </p>
                              )}
                            </div>
                            <ProductRail
                              products={a.products}
                              onAddToCart={addToCart}
                              onBuyNow={buyNow}
                              busy={busy}
                            />
                          </>
                        )}
                        {a.kind === "cart" && (
                          <CartSummary
                            cart={a.cart}
                            busy={busy}
                            onCreateCheckout={(id) =>
                              act("create_checkout", { cart_id: id }, "Creating checkout")
                            }
                          />
                        )}
                        {a.kind === "checkout" && (
                          <CheckoutSummary
                            checkout={a.checkout}
                            busy={busy}
                            onRequestApproval={(id) =>
                              act("request_purchase_approval", { checkout_id: id }, "Requesting approval")
                            }
                            onCompleteCheckout={payWithRazorpay}
                            onRefresh={refreshCheckoutArtifact}
                          />
                        )}
                        {a.kind === "payment" && <PaymentSummary payment={a.payment} />}
                      </div>
                    ))}
                  </div>
                )}

                {turn.stoppedReason && turn.stoppedReason !== "final_response" && (
                  <p className="px-1 text-xs text-amber-600 dark:text-amber-400">
                    Turn ended early: {turn.stoppedReason.replace(/_/g, " ")}
                  </p>
                )}
              </div>
            );
          })
        )}

        {sending && <Thinking elapsed={elapsed} />}
        {acting && !sending && (
          <p className="chat-meta px-1">Running tool…</p>
        )}
        <div ref={endRef} />
      </div>

      <form onSubmit={onSubmit} className="border-t border-zinc-200 pt-4 dark:border-zinc-800">
        <div className="chat-composer">
          <textarea
            ref={textareaRef}
            rows={1}
            className="chat-textarea"
            placeholder={
              !agentId
                ? "Create an agent first"
                : isSupport
                  ? "Ask about an order, payment, return, or product…"
                  : isCompanion
                    ? "Ask about revenue, customers, or a campaign…"
                    : "Ask for a product, or say what you want to buy…"
            }
            value={input}
            disabled={!agentId || sending}
            onChange={(e) => {
              setInput(e.target.value);
              autoGrow(e.target);
            }}
            onKeyDown={onKeyDown}
          />
          <button
            type="submit"
            disabled={!agentId || sending || !input.trim()}
            className="btn-primary shrink-0"
          >
            {sending ? "Sending…" : "Send"}
          </button>
        </div>
        <p className="mt-2 px-1 text-[11px] text-zinc-400 dark:text-zinc-500">
          <kbd className="font-sans font-medium">Enter</kbd> to send ·{" "}
          <kbd className="font-sans font-medium">Shift+Enter</kbd> for a new line · the agent
          can never move money without your approval
        </p>
      </form>
    </div>
  );
}

/* ---------------------------------------------------------------------- */

function EmptyState({
  title,
  body,
  action,
}: {
  title: string;
  body: string;
  action?: React.ReactNode;
}) {
  return (
    <div className="rounded-xl border border-dashed border-zinc-300 px-6 py-8 text-center dark:border-zinc-700">
      <h2 className="text-sm font-semibold text-zinc-900 dark:text-zinc-100">{title}</h2>
      <p className="mx-auto mt-1.5 max-w-md text-sm leading-relaxed text-zinc-500 dark:text-zinc-400">
        {body}
      </p>
      {action && <div className="mt-4 flex justify-center">{action}</div>}
    </div>
  );
}

function Thinking({ elapsed }: { elapsed: number }) {
  return (
    <div className="acs-rise flex items-center gap-2.5 px-1">
      <span className="flex gap-1" aria-hidden>
        {[0, 1, 2].map((i) => (
          <span
            key={i}
            className="h-1.5 w-1.5 rounded-full bg-zinc-400 dark:bg-zinc-500"
            style={{
              animation: "acs-pulse-dot 1.2s ease-in-out infinite",
              animationDelay: `${i * 0.16}s`,
            }}
          />
        ))}
      </span>
      <span className="text-sm text-zinc-500 dark:text-zinc-400">
        Running inference{elapsed > 0 && <span className="tabular"> · {elapsed}s</span>}
      </span>
    </div>
  );
}

function ToolCall({ step }: { step: ChatStep }) {
  const [open, setOpen] = useState(false);
  const decision = extractDecision(step.tool_output);
  const needsApproval = decision === "REQUIRES_APPROVAL";
  const denied = decision === "DENY";
  const failed = Boolean(step.error);

  return (
    <div className="chat-tool">
      <button onClick={() => setOpen((o) => !o)} className="chat-tool-header" aria-expanded={open}>
        <StatusDot failed={failed} denied={denied} pending={needsApproval} />
        <span className="font-mono font-medium text-zinc-800 dark:text-zinc-200">
          {step.tool_name}
        </span>
        {decision && <DecisionPill decision={decision} />}
        <span className="ml-auto flex items-center gap-2.5">
          {step.duration_ms > 0 && (
            <span className="tabular text-zinc-400 dark:text-zinc-500">{step.duration_ms}ms</span>
          )}
          <svg
            className={`h-3 w-3 text-zinc-400 transition-transform ${open ? "rotate-90" : ""}`}
            viewBox="0 0 12 12"
            fill="none"
            aria-hidden
          >
            <path d="M4.5 2.5L8 6l-3.5 3.5" stroke="currentColor" strokeWidth="1.5" strokeLinecap="round" />
          </svg>
        </span>
      </button>

      {failed && (
        <p className="border-t border-zinc-200 px-3 py-2 font-mono text-[11px] leading-relaxed text-red-600 dark:border-zinc-800 dark:text-red-400">
          {step.error}
        </p>
      )}

      {needsApproval && (
        <div className="flex items-center justify-between gap-3 border-t border-amber-200 bg-amber-50/60 px-3 py-2 dark:border-amber-900/50 dark:bg-amber-950/30">
          <p className="text-xs text-amber-800 dark:text-amber-300">
            This purchase needs your approval before payment.
          </p>
          <Link
            href="/dashboard/approvals"
            className="shrink-0 text-xs font-semibold text-amber-900 underline decoration-amber-400 underline-offset-2 hover:decoration-amber-600 dark:text-amber-200"
          >
            Review
          </Link>
        </div>
      )}

      {open && (
        <div className="space-y-2.5 border-t border-zinc-200 px-3 py-2.5 dark:border-zinc-800">
          <Json label="Input" value={step.tool_input} />
          <Json label="Output" value={step.tool_output} />
        </div>
      )}
    </div>
  );
}

function StatusDot({
  failed,
  denied,
  pending,
}: {
  failed: boolean;
  denied: boolean;
  pending: boolean;
}) {
  const tone = failed || denied ? "bg-red-500" : pending ? "bg-amber-500" : "bg-green-500";
  return (
    <span
      className={`h-1.5 w-1.5 shrink-0 rounded-full ${tone}`}
      aria-label={failed || denied ? "failed" : pending ? "needs approval" : "succeeded"}
    />
  );
}

function DecisionPill({ decision }: { decision: string }) {
  const tone =
    decision === "DENY"
      ? "border-red-200 bg-red-50 text-red-700 dark:border-red-900 dark:bg-red-950/50 dark:text-red-300"
      : decision === "REQUIRES_APPROVAL"
        ? "border-amber-200 bg-amber-50 text-amber-800 dark:border-amber-900 dark:bg-amber-950/50 dark:text-amber-300"
        : "border-green-200 bg-green-50 text-green-700 dark:border-green-900 dark:bg-green-950/50 dark:text-green-300";
  return (
    <span className={`rounded-full border px-1.5 py-0.5 text-[10px] font-semibold uppercase tracking-wide ${tone}`}>
      {decision.replace(/_/g, " ")}
    </span>
  );
}

function Json({ label, value }: { label: string; value: unknown }) {
  if (value === null || value === undefined) return null;
  return (
    <div>
      <p className="chat-meta mb-1">{label}</p>
      <pre className="chat-json">{JSON.stringify(value, null, 2)}</pre>
    </div>
  );
}

function extractDecision(output: Record<string, unknown> | null): string | null {
  if (!output) return null;
  const record = output.decision_record as Record<string, unknown> | undefined;
  const decision = record?.decision ?? output.decision;
  return typeof decision === "string" ? decision : null;
}
