"""Aggregates individual rules (policy/rules.py) into one PolicyResult.

Evaluation order matters and mirrors prompt.md s19-20:
  1. Hard denies first (missing scope, inventory, category) -- any DENY here
     short-circuits with no further evaluation.
  2. Max transaction limit -- DENY if exceeded.
  3. Daily spend limit -- DENY if exceeded.
  4. Approval threshold -- REQUIRES_APPROVAL if exceeded, else ALLOW.
  5. New-merchant-requires-approval -- can upgrade an ALLOW to REQUIRES_APPROVAL.

The final decision is the most restrictive one reached (DENY > REQUIRES_APPROVAL
> ALLOW). Every rule's evidence is carried into the final PolicyResult so the
explanation layer (audit/decisions.py) never has to fabricate a fact.
"""
from __future__ import annotations

from agent_commerce.core.result import Evidence, PolicyResult
from agent_commerce.core.types import PolicyDecision
from agent_commerce.policy import rules
from agent_commerce.policy.models import PolicyContext

_SEVERITY = {PolicyDecision.ALLOW: 0, PolicyDecision.REQUIRES_APPROVAL: 1, PolicyDecision.DENY: 2}


def evaluate_purchase(ctx: PolicyContext, *, requested_quantity: int = 1) -> PolicyResult:
    reason_codes: list[str] = []
    evidence: list[Evidence] = []
    decision = PolicyDecision.ALLOW

    def apply(outcome: rules.RuleOutcome | None) -> bool:
        """Returns True if evaluation should stop (a DENY was reached)."""
        nonlocal decision
        if outcome is None:
            return False
        reason_codes.append(outcome.reason_code)
        evidence.extend(outcome.evidence)
        if _SEVERITY[outcome.decision] > _SEVERITY[decision]:
            decision = outcome.decision
        return outcome.decision == PolicyDecision.DENY

    for outcome in (
        rules.rule_required_scope(ctx, "payment:request"),
        rules.rule_inventory_available(ctx, requested_quantity),
        rules.rule_category(ctx),
    ):
        if apply(outcome):
            return _build_result(decision, reason_codes, evidence, ctx)

    if apply(rules.rule_max_transaction(ctx)):
        return _build_result(decision, reason_codes, evidence, ctx)

    if apply(rules.rule_daily_spend_limit(ctx)):
        return _build_result(decision, reason_codes, evidence, ctx)

    apply(rules.rule_approval_threshold(ctx))
    apply(rules.rule_new_merchant(ctx))

    return _build_result(decision, reason_codes, evidence, ctx)


def _build_result(
    decision: PolicyDecision, reason_codes: list[str], evidence: list[Evidence], ctx: PolicyContext
) -> PolicyResult:
    return PolicyResult(
        decision=decision,
        reason_codes=tuple(reason_codes),
        evidence=tuple(evidence),
        policy_version=ctx.snapshot.policy_version,
        user_constraints={
            "max_transaction_amount": str(ctx.snapshot.max_transaction_amount),
            "daily_spend_limit": str(ctx.snapshot.daily_spend_limit),
            "approval_threshold": str(ctx.snapshot.approval_threshold),
        },
    )


def explain(result: PolicyResult, *, amount: str, currency: str) -> str:
    """Deterministic natural-language rendering of a PolicyResult. Every clause
    here maps 1:1 to a reason code already present in `result.reason_codes` --
    this function must never introduce a fact not already in the evidence list."""
    constraints = result.user_constraints
    max_amt = constraints.get("max_transaction_amount")
    threshold = constraints.get("approval_threshold")

    if result.decision == PolicyDecision.DENY:
        if rules.REASON_ABOVE_MAX_TRANSACTION in result.reason_codes:
            return f"This purchase of {currency} {amount} exceeds your maximum transaction limit of {currency} {max_amt}."
        if rules.REASON_ABOVE_DAILY_LIMIT in result.reason_codes:
            return "This purchase would exceed your daily spending limit."
        if rules.REASON_CATEGORY_NOT_ALLOWED in result.reason_codes or rules.REASON_BLOCKED_CATEGORY in result.reason_codes:
            return "This purchase's category is not permitted by your policy."
        if rules.REASON_OUT_OF_STOCK in result.reason_codes:
            return "This item does not have enough inventory available."
        if rules.REASON_MISSING_SCOPE in result.reason_codes:
            return "This agent does not have permission to request payments."
        return "This purchase was denied by your policy."

    if result.decision == PolicyDecision.REQUIRES_APPROVAL:
        if rules.REASON_ABOVE_APPROVAL_THRESHOLD in result.reason_codes:
            return (
                f"The purchase is within your {currency} {max_amt} maximum, "
                f"but your policy requires approval for purchases above {currency} {threshold}."
            )
        if rules.REASON_NEW_MERCHANT_REQUIRES_APPROVAL in result.reason_codes:
            return "Your policy requires approval for purchases from a new merchant."
        return "This purchase requires your approval."

    return f"This purchase of {currency} {amount} is within your policy limits and was approved automatically."
