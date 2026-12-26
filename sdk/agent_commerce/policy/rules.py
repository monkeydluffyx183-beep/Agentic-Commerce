"""Individual deterministic policy rules.

Each rule is a pure function: (PolicyContext) -> RuleOutcome | None. Returning
None means the rule did not fire (no evidence to contribute). Rules never raise
for a normal business outcome -- policy/evaluator.py aggregates outcomes into a
single PolicyResult. This file has no I/O and no LLM involvement whatsoever,
satisfying prompt.md s19/s20: the policy engine is deterministic and never
trusts the LLM.
"""
from __future__ import annotations

from dataclasses import dataclass

from agent_commerce.core.result import Evidence
from agent_commerce.core.types import PolicyDecision
from agent_commerce.policy.models import PolicyContext

# Stable, machine-readable reason codes. Never invent ad-hoc strings elsewhere --
# add a new constant here so audit/explanation consumers have a closed set.
REASON_BLOCKED_CATEGORY = "BLOCKED_CATEGORY"
REASON_CATEGORY_NOT_ALLOWED = "CATEGORY_NOT_ALLOWED"
REASON_ABOVE_MAX_TRANSACTION = "ABOVE_MAX_TRANSACTION_LIMIT"
REASON_WITHIN_MAX_TRANSACTION = "WITHIN_MAX_TRANSACTION_LIMIT"
REASON_ABOVE_DAILY_LIMIT = "ABOVE_DAILY_SPEND_LIMIT"
REASON_WITHIN_DAILY_LIMIT = "WITHIN_DAILY_SPEND_LIMIT"
REASON_ABOVE_APPROVAL_THRESHOLD = "ABOVE_AUTONOMOUS_THRESHOLD"
REASON_WITHIN_APPROVAL_THRESHOLD = "WITHIN_AUTONOMOUS_THRESHOLD"
REASON_NEW_MERCHANT_REQUIRES_APPROVAL = "NEW_MERCHANT_REQUIRES_APPROVAL"
REASON_OUT_OF_STOCK = "INSUFFICIENT_INVENTORY"
REASON_MISSING_SCOPE = "MISSING_REQUIRED_SCOPE"


@dataclass(frozen=True, slots=True)
class RuleOutcome:
    decision: PolicyDecision
    reason_code: str
    evidence: tuple[Evidence, ...]


def rule_required_scope(ctx: PolicyContext, required_scope: str) -> RuleOutcome | None:
    if required_scope not in ctx.scopes:
        return RuleOutcome(
            PolicyDecision.DENY,
            REASON_MISSING_SCOPE,
            (Evidence("required_scope", required_scope), Evidence("granted_scopes", list(ctx.scopes))),
        )
    return None


def rule_inventory_available(ctx: PolicyContext, requested_quantity: int) -> RuleOutcome | None:
    if ctx.inventory_quantity is not None and ctx.inventory_quantity < requested_quantity:
        return RuleOutcome(
            PolicyDecision.DENY,
            REASON_OUT_OF_STOCK,
            (
                Evidence("inventory_available", ctx.inventory_quantity),
                Evidence("quantity_requested", requested_quantity),
            ),
        )
    return None


def rule_category(ctx: PolicyContext) -> RuleOutcome | None:
    category = ctx.category
    snap = ctx.snapshot
    if category is not None and category in snap.blocked_categories:
        return RuleOutcome(
            PolicyDecision.DENY,
            REASON_BLOCKED_CATEGORY,
            (Evidence("category", category), Evidence("blocked_categories", list(snap.blocked_categories))),
        )
    if snap.allowed_categories and category is not None and category not in snap.allowed_categories:
        return RuleOutcome(
            PolicyDecision.DENY,
            REASON_CATEGORY_NOT_ALLOWED,
            (Evidence("category", category), Evidence("allowed_categories", list(snap.allowed_categories))),
        )
    return None


def rule_max_transaction(ctx: PolicyContext) -> RuleOutcome:
    snap = ctx.snapshot
    if ctx.amount > snap.max_transaction_amount:
        return RuleOutcome(
            PolicyDecision.DENY,
            REASON_ABOVE_MAX_TRANSACTION,
            (Evidence("amount", str(ctx.amount)), Evidence("max_transaction_amount", str(snap.max_transaction_amount))),
        )
    return RuleOutcome(
        PolicyDecision.ALLOW,
        REASON_WITHIN_MAX_TRANSACTION,
        (Evidence("amount", str(ctx.amount)), Evidence("max_transaction_amount", str(snap.max_transaction_amount))),
    )


def rule_daily_spend_limit(ctx: PolicyContext) -> RuleOutcome:
    snap = ctx.snapshot
    projected = ctx.daily_spend_so_far + ctx.amount
    if projected > snap.daily_spend_limit:
        return RuleOutcome(
            PolicyDecision.DENY,
            REASON_ABOVE_DAILY_LIMIT,
            (
                Evidence("daily_spend_so_far", str(ctx.daily_spend_so_far)),
                Evidence("amount", str(ctx.amount)),
                Evidence("daily_spend_limit", str(snap.daily_spend_limit)),
            ),
        )
    return RuleOutcome(
        PolicyDecision.ALLOW,
        REASON_WITHIN_DAILY_LIMIT,
        (
            Evidence("daily_spend_so_far", str(ctx.daily_spend_so_far)),
            Evidence("amount", str(ctx.amount)),
            Evidence("daily_spend_limit", str(snap.daily_spend_limit)),
        ),
    )


def rule_approval_threshold(ctx: PolicyContext) -> RuleOutcome:
    snap = ctx.snapshot
    if ctx.amount > snap.approval_threshold:
        return RuleOutcome(
            PolicyDecision.REQUIRES_APPROVAL,
            REASON_ABOVE_APPROVAL_THRESHOLD,
            (Evidence("amount", str(ctx.amount)), Evidence("approval_threshold", str(snap.approval_threshold))),
        )
    return RuleOutcome(
        PolicyDecision.ALLOW,
        REASON_WITHIN_APPROVAL_THRESHOLD,
        (Evidence("amount", str(ctx.amount)), Evidence("approval_threshold", str(snap.approval_threshold))),
    )


def rule_new_merchant(ctx: PolicyContext) -> RuleOutcome | None:
    if ctx.snapshot.require_approval_for_new_merchant and ctx.is_new_merchant_for_user:
        return RuleOutcome(
            PolicyDecision.REQUIRES_APPROVAL,
            REASON_NEW_MERCHANT_REQUIRES_APPROVAL,
            (Evidence("merchant_id", ctx.merchant_id), Evidence("is_new_merchant", True)),
        )
    return None
