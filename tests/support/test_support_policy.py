"""SupportDecisionPolicy: AUTO_HANDLE vs ESCALATE.

Adapted from the customer_support_agent project's test_agent_policy.py --
including its four named failure modes (sarcasm contradiction, staff
grievance, critical-item handling, gate dispute) -- re-cut for e-commerce,
plus this system's money rule (refund execution escalates) and credentials
rule. Pure Python: intent/confidence are passed in explicitly, exactly as
the original's tests did.
"""
from __future__ import annotations

import pytest
from agent_commerce.support.policy import SupportDecisionPolicy
from agent_commerce.support.taxonomy import SupportIntent


@pytest.fixture(scope="module")
def policy() -> SupportDecisionPolicy:
    return SupportDecisionPolicy()


def decide(policy, message, intent, confidence=0.9, retrieval=0.8):
    return policy.evaluate(message, intent, intent_confidence=confidence, retrieval_similarity=retrieval)


def test_policy_escalates_safety_and_medical(policy):
    d = decide(policy, "I had an allergic reaction to this cream and saw a doctor", SupportIntent.SAFETY_OR_MEDICAL)
    assert d.action == "ESCALATE" and d.risk_level == "high" and d.rule == "safety_medical"


def test_policy_escalates_credentials_shared_in_chat(policy):
    d = decide(policy, "my password is hunter2 please fix my account", SupportIntent.ACCOUNT_QUESTION)
    assert d.action == "ESCALATE" and d.rule == "credentials_shared"


def test_policy_escalates_legal_threats(policy):
    d = decide(policy, "My lawyer will sue you, chargeback incoming", SupportIntent.LEGAL_OR_DISPUTE)
    assert d.action == "ESCALATE" and d.rule == "legal_dispute"


def test_policy_escalates_profanity_and_anger(policy):
    d = decide(policy, "This is fucking horrible, disgusting service", SupportIntent.COMPLAINT)
    assert d.action == "ESCALATE"


def test_policy_escalates_double_charge_report(policy):
    d = decide(policy, "I was charged twice for the same order", SupportIntent.PAYMENT_FAILED)
    assert d.action == "ESCALATE" and d.rule == "double_charge"


def test_failure_mode_1_sarcasm_escalated(policy):
    d = decide(
        policy,
        "Thank you so much for the wonderful service, my order still hasn't arrived in 3 weeks, nightmare",
        SupportIntent.PRAISE,
    )
    assert d.action == "ESCALATE" and d.rule == "sarcasm_contradiction"


def test_failure_mode_2_staff_insult_escalated(policy):
    d = decide(policy, "Your support agent was rude and refused to help me", SupportIntent.COMPLAINT)
    assert d.action == "ESCALATE" and d.rule in {"staff_grievance", "service_complaint"}


def test_damaged_item_claim_escalated(policy):
    d = decide(policy, "The item arrived damaged and cracked", SupportIntent.DAMAGED_OR_MISSING_ITEM)
    assert d.action == "ESCALATE" and d.rule == "damaged_item_claim"


def test_refund_execution_escalated(policy):
    """Issuing a refund moves money -- the support agent explains policy but
    a human executes it (the commerce flow's approval rule, support-side)."""
    d = decide(policy, "I want a refund please, give me my money back", SupportIntent.REFUND_REQUEST)
    assert d.action == "ESCALATE" and d.rule == "refund_execution"


def test_service_complaint_escalated(policy):
    d = decide(policy, "Terrible service, nobody helped me at all", SupportIntent.COMPLAINT)
    assert d.action == "ESCALATE" and d.rule == "service_complaint"


def test_low_confidence_gated_to_human(policy):
    d = decide(policy, "hmm, about that thing", SupportIntent.ORDER_TRACKING, confidence=0.10)
    assert d.action == "ESCALATE" and d.rule == "low_confidence"


def test_weak_retrieval_gated_to_human(policy):
    d = decide(policy, "Where is my order?", SupportIntent.ORDER_TRACKING, confidence=0.95, retrieval=0.0)
    assert d.action == "ESCALATE" and d.rule == "low_confidence"


def test_policy_auto_handles_routine_praise(policy):
    d = decide(policy, "Thank you so much, amazing service!", SupportIntent.PRAISE)
    assert d.action == "AUTO_HANDLE" and d.risk_level == "low"


def test_policy_auto_handles_social_greeting(policy):
    d = decide(policy, "Hi there, good morning", SupportIntent.SOCIAL)
    assert d.action == "AUTO_HANDLE"


def test_policy_auto_handles_order_tracking(policy):
    d = decide(policy, "Where is my order?", SupportIntent.ORDER_TRACKING)
    assert d.action == "AUTO_HANDLE" and d.rule == "safe_auto_handle"


def test_policy_auto_handles_payment_failure_without_double_charge(policy):
    d = decide(policy, "My payment failed at checkout", SupportIntent.PAYMENT_FAILED)
    assert d.action == "AUTO_HANDLE"


def test_every_decision_carries_a_reason(policy):
    for message, intent in [
        ("Where is my order?", SupportIntent.ORDER_TRACKING),
        ("I want a refund", SupportIntent.REFUND_REQUEST),
        ("asdf", SupportIntent.UNKNOWN),
    ]:
        d = decide(policy, message, intent, confidence=0.9, retrieval=0.8)
        assert d.reason and d.rule
