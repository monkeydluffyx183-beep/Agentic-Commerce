"""SupportWorkflow end-to-end (pure): classify -> retrieve -> decide -> draft.

The grounding assertions are the point of the port: auto-handled replies
must be composed from KB evidence (and verified facts passed in), and
escalated replies must never promise an outcome -- above all, never a
refund -- the way the original project's groundedness scoring checked.
"""
from __future__ import annotations

import pytest
from agent_commerce.support.graph import SupportWorkflow
from agent_commerce.support.taxonomy import SupportIntent


@pytest.fixture(scope="module")
def workflow() -> SupportWorkflow:
    return SupportWorkflow()


def test_auto_handled_tracking_reply_is_grounded(workflow):
    outcome = workflow.run("Where is my order?")
    assert outcome.action == "AUTO_HANDLE"
    assert outcome.intent is SupportIntent.ORDER_TRACKING
    assert outcome.evidence  # retrieval actually grounded this reply
    assert "tracking" in outcome.reply.lower()
    assert not outcome.ticket_required


def test_verified_facts_are_the_only_order_claim(workflow):
    outcome = workflow.run(
        "Where is my order?", order_facts={"order_id": "ord-123", "status": "out for delivery"}
    )
    assert "ord-123" in outcome.reply and "out for delivery" in outcome.reply
    # Without facts the workflow must not invent a status/order id.
    bare = workflow.run("Where is my order?")
    assert "ord-123" not in bare.reply


def test_payment_failure_reply_warns_about_secrets(workflow):
    outcome = workflow.run("My payment failed at checkout")
    assert outcome.action == "AUTO_HANDLE"
    assert "never" in outcome.reply.lower() and "otp" in outcome.reply.lower()


def test_refund_request_escalates_without_promising_money(workflow):
    outcome = workflow.run("Please refund my payment, I want my money back")
    assert outcome.action == "ESCALATE"
    assert outcome.ticket_required
    lowered = outcome.reply.lower()
    assert "will be refunded" not in lowered
    assert "specialist" in lowered  # routed to a human, not resolved by the agent


def test_legal_threat_escalates(workflow):
    outcome = workflow.run("I will file a chargeback, my lawyer will handle this")
    assert outcome.action == "ESCALATE" and outcome.risk_level == "high"


def test_allergic_reaction_escalates_immediately(workflow):
    outcome = workflow.run("My child got sick after using this product, we saw a doctor")
    assert outcome.action == "ESCALATE"
    assert outcome.rule == "safety_medical"


def test_credentials_in_chat_get_safety_reply(workflow):
    outcome = workflow.run("my password is hunter2, please change my address")
    assert outcome.action == "ESCALATE"
    assert outcome.rule == "credentials_shared"
    assert "never" in outcome.reply.lower()


def test_plain_and_langgraph_executors_agree():
    """graph.py runs identical nodes via LangGraph (when installed) or a
    plain executor; the verdicts must not depend on which backend ran."""
    plain = SupportWorkflow(use_langgraph=False)
    graphed = SupportWorkflow(use_langgraph=True)
    for message in [
        "Where is my order?",
        "Thank you, great service!",
        "I want a refund please",
        "The item arrived damaged",
    ]:
        a, b = plain.run(message), graphed.run(message)
        assert (a.intent, a.action) == (b.intent, b.action), message


def test_outcome_is_serialisable_for_mcp(workflow):
    payload = workflow.run("How do I return this item?").as_dict()
    for key in ("intent", "intent_confidence", "action", "reply", "evidence", "ticket_required", "latency_ms"):
        assert key in payload
    assert payload["intent"] == "return_or_exchange"
