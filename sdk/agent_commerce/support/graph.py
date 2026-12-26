"""Support workflow: classify -> retrieve -> decide -> respond/escalate.

Port of the customer_support_agent project's LangGraph ``SupportAgentWorkflow``
(same node order, same AUTO_HANDLE/ESCALATE branching, same
"ground the reply in retrieved resolutions, never invent policy" discipline),
with two deliberate adaptations for this codebase:

* **No hard LangGraph dependency.** The graph is built with LangGraph when
  the package is installed (``support`` extra in sdk/pyproject.toml) and
  otherwise runs the identical node functions as a plain sequential state
  machine. The commerce SDK must import and test cleanly in environments
  without the support extra -- the original project could assume LangGraph
  because it was its only runtime; here it is one persona among three.
* **No LLM in the loop by default.** The original drafts replies with an
  Ollama synthesis step guarded by sanitisation. Here the draft is composed
  deterministically from the retrieved resolution + verified order facts.
  An LLM may *reword* that draft in the chat persona
  (agent/prompts.py:SUPPORT_SYSTEM_PROMPT) but the facts it may state come
  from this workflow's output -- the agent runtime's existing rule that the
  LLM explains tool results and never computes/authorises applies verbatim.

The workflow is pure: no DB, no I/O. support/service.py owns persistence
(ticket creation on ESCALATE, audit) and passes verified order facts in.
"""
from __future__ import annotations

import logging
import time
from dataclasses import dataclass, field
from typing import Any, NotRequired, TypedDict

from agent_commerce.support.classifier import ClassificationResult, IntentClassifier
from agent_commerce.support.kb import RESOLUTION_TEMPLATES
from agent_commerce.support.policy import SupportDecisionPolicy, SupportPolicyDecision
from agent_commerce.support.retrieval import GroundedSupportStore, RetrievedDocument
from agent_commerce.support.taxonomy import SupportIntent

logger = logging.getLogger(__name__)

# Intents whose resolution template is already written as an escalation
# ("a specialist will..."), so the escalate node can use it directly.
_ESCALATE_TEMPLATE_INTENTS = frozenset(
    {
        SupportIntent.REFUND_REQUEST,
        SupportIntent.DAMAGED_OR_MISSING_ITEM,
        SupportIntent.COMPLAINT,
        SupportIntent.LEGAL_OR_DISPUTE,
        SupportIntent.SAFETY_OR_MEDICAL,
        SupportIntent.UNKNOWN,
    }
)


class SupportAgentState(TypedDict):
    customer_message: str
    order_facts: NotRequired[dict[str, Any] | None]
    intent: NotRequired[str]
    intent_confidence: NotRequired[float]
    best_cosine: NotRequired[float]
    retrieved: NotRequired[list[RetrievedDocument]]
    retrieval_similarity: NotRequired[float]
    action: NotRequired[str]
    action_reason: NotRequired[str]
    risk_level: NotRequired[str]
    rule: NotRequired[str]
    draft_reply: NotRequired[str]
    ticket_required: NotRequired[bool]
    evidence: NotRequired[list[str]]


@dataclass(frozen=True, slots=True)
class SupportOutcome:
    """One completed support turn, ready for the service layer to persist."""

    intent: SupportIntent
    intent_confidence: float
    best_cosine: float
    retrieval_similarity: float
    action: str  # "AUTO_HANDLE" | "ESCALATE"
    action_reason: str
    risk_level: str
    rule: str
    reply: str
    evidence: list[str] = field(default_factory=list)  # retrieved doc ids
    ticket_required: bool = False
    latency_ms: float = 0.0

    def as_dict(self) -> dict:
        return {
            "intent": self.intent.value,
            "intent_confidence": self.intent_confidence,
            "best_cosine": self.best_cosine,
            "retrieval_similarity": self.retrieval_similarity,
            "action": self.action,
            "action_reason": self.action_reason,
            "risk_level": self.risk_level,
            "rule": self.rule,
            "reply": self.reply,
            "evidence": list(self.evidence),
            "ticket_required": self.ticket_required,
            "latency_ms": round(self.latency_ms, 2),
        }


def _facts_sentence(order_facts: dict[str, Any] | None) -> str:
    """The ONLY order-specific sentence the workflow may state.

    ``order_facts`` is assembled by support/service.py *after* ownership and
    scope checks on a real Order row -- the graph itself never loads orders,
    so it cannot leak another customer's status or invent one."""
    if not order_facts:
        return ""
    order_id = order_facts.get("order_id")
    status = order_facts.get("status")
    if not order_id or not status:
        return ""
    return f"Checking your order {order_id}: it is currently {status}."


class SupportWorkflow:
    """Classify -> retrieve -> policy-decide -> draft (the support graph)."""

    def __init__(
        self,
        classifier: IntentClassifier | None = None,
        store: GroundedSupportStore | None = None,
        policy: SupportDecisionPolicy | None = None,
        *,
        use_langgraph: bool = True,
    ) -> None:
        self.classifier = classifier or IntentClassifier()
        self.store = store or GroundedSupportStore.from_default()
        self.policy = policy or SupportDecisionPolicy()
        self._use_langgraph = use_langgraph
        self._graph = self._build_langgraph() if use_langgraph else None

    # -- nodes (shared verbatim by the LangGraph and plain executors) -------
    def _classify_node(self, state: SupportAgentState) -> dict[str, Any]:
        result: ClassificationResult = self.classifier.predict_one(state["customer_message"])
        return {
            "intent": result.intent.value,
            "intent_confidence": result.confidence,
            "best_cosine": result.best_cosine,
        }

    def _retrieve_node(self, state: SupportAgentState) -> dict[str, Any]:
        retrieved = self.store.retrieve(state["customer_message"], top_k=3)
        return {
            "retrieved": retrieved,
            "retrieval_similarity": retrieved[0].score if retrieved else 0.0,
            "evidence": [d.doc_id for d in retrieved],
        }

    def _decide_node(self, state: SupportAgentState) -> dict[str, Any]:
        decision: SupportPolicyDecision = self.policy.evaluate(
            state["customer_message"],
            state.get("intent", "unknown"),
            intent_confidence=state.get("intent_confidence", 0.0),
            retrieval_similarity=state.get("retrieval_similarity", 0.0),
        )
        return {
            "action": decision.action,
            "action_reason": decision.reason,
            "risk_level": decision.risk_level,
            "rule": decision.rule,
            "ticket_required": decision.action == "ESCALATE",
        }

    def _respond_auto_node(self, state: SupportAgentState) -> dict[str, Any]:
        intent = SupportIntent(state.get("intent", "unknown"))
        retrieved: list[RetrievedDocument] = state.get("retrieved", [])  # type: ignore[assignment]
        if retrieved and retrieved[0].intent is intent:
            resolution = retrieved[0].resolution
        else:
            resolution = RESOLUTION_TEMPLATES[intent]
        facts = _facts_sentence(state.get("order_facts"))
        reply = f"{facts} {resolution}".strip() if facts else resolution
        return {"draft_reply": reply}

    def _respond_escalate_node(self, state: SupportAgentState) -> dict[str, Any]:
        intent = SupportIntent(state.get("intent", "unknown"))
        rule = state.get("rule", "")
        facts = _facts_sentence(state.get("order_facts"))
        if rule == "credentials_shared":
            reply = (
                "For your safety, please never share passwords, OTPs, CVV, or card "
                "numbers in chat — our team will never ask for them, and anything "
                "shared here should be changed immediately from your account's "
                "security settings. I've escalated this to a human specialist who "
                "will help you securely."
            )
        elif intent in _ESCALATE_TEMPLATE_INTENTS:
            reply = RESOLUTION_TEMPLATES[intent]
        else:
            reply = (
                "Thanks for your message — I want to be accurate here, so I've "
                "flagged this for a human specialist from the store team, who "
                "will follow up personally."
            )
        if facts:
            reply = f"{facts} {reply}"
        return {"draft_reply": reply}

    # -- executors -----------------------------------------------------------
    def _run_plain(self, state: SupportAgentState) -> SupportAgentState:
        for node in (self._classify_node, self._retrieve_node, self._decide_node):
            state.update(node(state))  # type: ignore[typeddict-item]
        if state.get("action") == "ESCALATE":
            state.update(self._respond_escalate_node(state))
        else:
            state.update(self._respond_auto_node(state))
        return state

    def _build_langgraph(self):
        try:
            from langgraph.graph import END, START, StateGraph
        except Exception as exc:  # pragma: no cover - langgraph is optional
            logger.debug("langgraph unavailable (%s); using plain executor", exc)
            return None
        builder = StateGraph(SupportAgentState)
        builder.add_node("classify", self._classify_node)
        builder.add_node("retrieve", self._retrieve_node)
        builder.add_node("decide", self._decide_node)
        builder.add_node("respond_auto", self._respond_auto_node)
        builder.add_node("respond_escalate", self._respond_escalate_node)
        builder.add_edge(START, "classify")
        builder.add_edge("classify", "retrieve")
        builder.add_edge("retrieve", "decide")
        builder.add_conditional_edges(
            "decide",
            lambda s: s.get("action", "ESCALATE"),
            {"AUTO_HANDLE": "respond_auto", "ESCALATE": "respond_escalate"},
        )
        builder.add_edge("respond_auto", END)
        builder.add_edge("respond_escalate", END)
        return builder.compile()

    def run(self, customer_message: str, *, order_facts: dict[str, Any] | None = None) -> SupportOutcome:
        started = time.perf_counter()
        initial: SupportAgentState = {
            "customer_message": customer_message,
            "order_facts": order_facts,
        }
        if self._graph is not None:
            try:
                final: SupportAgentState = self._graph.invoke(initial)
            except Exception as exc:  # a broken graph backend must never break support
                logger.warning("langgraph run failed (%s); falling back to plain executor", exc)
                final = self._run_plain(dict(initial))
        else:
            final = self._run_plain(initial)
        intent = SupportIntent(final.get("intent", "unknown"))
        return SupportOutcome(
            intent=intent,
            intent_confidence=final.get("intent_confidence", 0.0),
            best_cosine=final.get("best_cosine", 0.0),
            retrieval_similarity=final.get("retrieval_similarity", 0.0),
            action=final.get("action", "ESCALATE"),
            action_reason=final.get("action_reason", ""),
            risk_level=final.get("risk_level", "low"),
            rule=final.get("rule", ""),
            reply=final.get("draft_reply", RESOLUTION_TEMPLATES[intent]),
            evidence=list(final.get("evidence", [])),
            ticket_required=bool(final.get("ticket_required", False)),
            latency_ms=(time.perf_counter() - started) * 1000,
        )
