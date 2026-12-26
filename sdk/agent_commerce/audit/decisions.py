"""Evidence-backed Decision Record (prompt.md s22).

`build_decision_record` is the ONLY place a user-facing explanation string is
attached to a policy outcome, and it delegates the actual sentence to
policy.evaluator.explain, which only ever renders facts already present in the
PolicyResult's evidence/reason_codes. Nothing here calls the LLM.
"""
from __future__ import annotations

from decimal import Decimal
from typing import Any

from agent_commerce.core.result import PolicyResult
from agent_commerce.policy.evaluator import explain


def build_decision_record(
    *,
    result: PolicyResult,
    action: str,
    amount: Decimal,
    currency: str,
    extra_evidence: dict[str, Any] | None = None,
) -> dict[str, Any]:
    record = result.to_dict()
    record["action"] = action
    if extra_evidence:
        record["evidence"].extend({"field": k, "value": v} for k, v in extra_evidence.items())
    record["explanation"] = explain(result, amount=str(amount), currency=currency)
    return record
