"""Customer-support agent package.

A third agent persona beside the shopper and merchant-companion agents,
ported from the standalone customer_support_agent project (LangGraph
intent -> retrieval -> policy -> reply/escalation workflow) and rebuilt on
this SDK's seams: the same MCP dispatcher (support:read/support:write
scopes), the same append-only audit ledger, and the same
"the agent proposes, a human disposes" rule as approvals and campaigns.

Public surface:

* ``SupportWorkflow`` (graph.py) -- pure classify/retrieve/decide/respond.
* ``SupportDecisionPolicy`` (policy.py) -- AUTO_HANDLE vs ESCALATE rules.
* ``IntentClassifier`` (classifier.py) -- TF-IDF prototype centroids.
* ``GroundedSupportStore`` (retrieval.py) -- KB + historical-pair retrieval.
* ``handle_support_message`` / ticket CRUD (service.py) -- DB-backed layer.
* ``evaluate_classifier`` (evaluation.py) -- golden-set metrics harness.
"""
from __future__ import annotations

from agent_commerce.support.classifier import ClassificationResult, IntentClassifier
from agent_commerce.support.evaluation import evaluate_classifier, load_golden_set
from agent_commerce.support.graph import SupportOutcome, SupportWorkflow
from agent_commerce.support.policy import SupportDecisionPolicy, SupportPolicyDecision
from agent_commerce.support.retrieval import (
    GroundedSupportStore,
    HistoricalResolutionStore,
    RetrievedDocument,
)
from agent_commerce.support.service import (
    create_support_ticket,
    get_support_ticket,
    handle_support_message,
    list_support_tickets,
    serialize_ticket,
    update_ticket,
)
from agent_commerce.support.taxonomy import AUTO_HANDLE_INTENTS, INTENT_LABELS, PROTOTYPES, SupportIntent

__all__ = [
    "AUTO_HANDLE_INTENTS",
    "INTENT_LABELS",
    "PROTOTYPES",
    "ClassificationResult",
    "GroundedSupportStore",
    "HistoricalResolutionStore",
    "IntentClassifier",
    "RetrievedDocument",
    "SupportDecisionPolicy",
    "SupportIntent",
    "SupportOutcome",
    "SupportPolicyDecision",
    "SupportWorkflow",
    "create_support_ticket",
    "evaluate_classifier",
    "get_support_ticket",
    "handle_support_message",
    "list_support_tickets",
    "load_golden_set",
    "serialize_ticket",
    "update_ticket",
]
