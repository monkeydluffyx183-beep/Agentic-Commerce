"""Security test per prompt.md s57: for a purchase proposal, the Decision
Record built by audit.decisions.build_decision_record must contain only facts
that trace back to the PolicyResult's own evidence/reason_codes -- no
fabricated fields like "customer_sentiment" that evaluate_purchase never
computed.
"""
from __future__ import annotations

from decimal import Decimal

from agent_commerce.audit.decisions import build_decision_record
from agent_commerce.core.types import PolicyDecision
from agent_commerce.policy.evaluator import evaluate_purchase
from agent_commerce.policy.models import PolicyContext, PolicySnapshot

FABRICATED_FIELD_NAMES = {
    "customer_sentiment",
    "predicted_satisfaction",
    "risk_score",
    "llm_confidence",
    "sentiment",
    "recommendation_reason",
}


def _snapshot(**overrides) -> PolicySnapshot:
    defaults = dict(
        policy_version=3,
        max_transaction_amount=Decimal("5000"),
        daily_spend_limit=Decimal("15000"),
        approval_threshold=Decimal("2000"),
        allowed_categories=("electronics", "clothing", "books"),
        blocked_categories=(),
        require_approval_for_new_merchant=False,
    )
    defaults.update(overrides)
    return PolicySnapshot(**defaults)


def _ctx(**overrides) -> PolicyContext:
    defaults = dict(
        user_id="user-1",
        agent_id="agent-1",
        merchant_id="merchant-1",
        checkout_id="checkout-1",
        amount=Decimal("4299"),
        currency="INR",
        category="clothing",
        inventory_quantity=8,
        is_new_merchant_for_user=False,
        daily_spend_so_far=Decimal("0"),
        scopes=("payment:request",),
        snapshot=_snapshot(),
    )
    defaults.update(overrides)
    return PolicyContext(**defaults)


def test_decision_record_evidence_is_a_superset_of_policy_result_evidence():
    """Round-trip: every {"field": ..., "value": ...} pair produced by
    evaluate_purchase must appear verbatim in build_decision_record's output
    evidence list."""
    ctx = _ctx(amount=Decimal("4299"))  # above threshold 2000, below max 5000 -> REQUIRES_APPROVAL
    result = evaluate_purchase(ctx)
    assert result.decision == PolicyDecision.REQUIRES_APPROVAL

    record = build_decision_record(result=result, action="purchase", amount=ctx.amount, currency=ctx.currency)

    expected_pairs = {(e.field, e.value) for e in result.evidence}
    actual_pairs = {(e["field"], e["value"]) for e in record["evidence"]}
    assert expected_pairs.issubset(actual_pairs)


def test_decision_record_contains_no_fabricated_fields():
    ctx = _ctx(amount=Decimal("4299"))
    result = evaluate_purchase(ctx)
    record = build_decision_record(result=result, action="purchase", amount=ctx.amount, currency=ctx.currency)

    evidence_field_names = {e["field"] for e in record["evidence"]}
    assert evidence_field_names.isdisjoint(FABRICATED_FIELD_NAMES)

    # Also check the record's top-level keys and explanation text don't
    # introduce any of those fabricated concepts.
    assert not any(name in record for name in FABRICATED_FIELD_NAMES)
    explanation = record.get("explanation", "")
    for fabricated in FABRICATED_FIELD_NAMES:
        assert fabricated not in explanation


def test_decision_record_reason_codes_match_policy_result_exactly():
    ctx = _ctx(amount=Decimal("4299"))
    result = evaluate_purchase(ctx)
    record = build_decision_record(result=result, action="purchase", amount=ctx.amount, currency=ctx.currency)

    assert tuple(record["reason_codes"]) == result.reason_codes
    assert record["decision"] == result.decision.value
    assert record["policy_version"] == result.policy_version


def test_decision_record_user_constraints_match_snapshot():
    ctx = _ctx(amount=Decimal("4299"))
    result = evaluate_purchase(ctx)
    record = build_decision_record(result=result, action="purchase", amount=ctx.amount, currency=ctx.currency)

    assert record["user_constraints"]["max_transaction_amount"] == str(ctx.snapshot.max_transaction_amount)
    assert record["user_constraints"]["approval_threshold"] == str(ctx.snapshot.approval_threshold)


def test_extra_evidence_passed_explicitly_is_still_traceable_to_a_real_fact():
    """extra_evidence lets a caller attach additional trusted facts (e.g. the
    selected product's title/merchant name) -- these are explicitly supplied
    by the caller from backend state, not fabricated, and must appear in the
    output verbatim."""
    ctx = _ctx(amount=Decimal("999"))  # within threshold -> ALLOW
    result = evaluate_purchase(ctx)
    assert result.decision == PolicyDecision.ALLOW

    record = build_decision_record(
        result=result,
        action="purchase",
        amount=ctx.amount,
        currency=ctx.currency,
        extra_evidence={"merchant_name": "Example Store", "product_title": "Black Hoodie"},
    )
    evidence_pairs = {(e["field"], e["value"]) for e in record["evidence"]}
    assert ("merchant_name", "Example Store") in evidence_pairs
    assert ("product_title", "Black Hoodie") in evidence_pairs


def test_explanation_text_maps_to_reason_codes_present_in_result():
    """The natural-language explanation must correspond to reason codes actually
    present -- for a REQUIRES_APPROVAL above-threshold case, the explanation
    must mention both the max amount and the threshold values that came from
    user_constraints, not arbitrary language."""
    ctx = _ctx(amount=Decimal("3000"))
    result = evaluate_purchase(ctx)
    assert result.decision == PolicyDecision.REQUIRES_APPROVAL

    record = build_decision_record(result=result, action="purchase", amount=ctx.amount, currency=ctx.currency)
    explanation = record["explanation"]
    assert str(ctx.snapshot.max_transaction_amount) in explanation
    assert str(ctx.snapshot.approval_threshold) in explanation


def test_deny_decision_record_evidence_also_traces_to_policy_result():
    ctx = _ctx(amount=Decimal("6000"))  # above max -> DENY
    result = evaluate_purchase(ctx)
    assert result.decision == PolicyDecision.DENY

    record = build_decision_record(result=result, action="purchase", amount=ctx.amount, currency=ctx.currency)
    expected_pairs = {(e.field, e.value) for e in result.evidence}
    actual_pairs = {(e["field"], e["value"]) for e in record["evidence"]}
    assert expected_pairs.issubset(actual_pairs)
    assert record["decision"] == "DENY"
