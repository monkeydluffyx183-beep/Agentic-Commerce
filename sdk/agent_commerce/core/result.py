"""Typed result objects for deterministic policy evaluation.

The policy engine never raises exceptions for a normal ALLOW/REQUIRES_APPROVAL/DENY
outcome -- it returns a PolicyResult so callers (commerce layer, MCP tools, API
routes) can render an evidence-backed explanation without unwinding a stack trace.
"""
from __future__ import annotations

from dataclasses import dataclass, field

from agent_commerce.core.types import PolicyDecision


@dataclass(frozen=True, slots=True)
class Evidence:
    field: str
    value: object


@dataclass(frozen=True, slots=True)
class PolicyResult:
    """Evidence-backed decision record. See core/types.py and audit/decisions.py.

    Every field here must trace back to a concrete backend fact -- never an LLM
    claim. `reason_codes` are stable machine-readable identifiers; `evidence` is
    the list of (field, value) facts that justified the decision.
    """

    decision: PolicyDecision
    reason_codes: tuple[str, ...]
    evidence: tuple[Evidence, ...]
    policy_version: int
    user_constraints: dict[str, object] = field(default_factory=dict)

    @property
    def allowed(self) -> bool:
        return self.decision == PolicyDecision.ALLOW

    @property
    def requires_approval(self) -> bool:
        return self.decision == PolicyDecision.REQUIRES_APPROVAL

    @property
    def denied(self) -> bool:
        return self.decision == PolicyDecision.DENY

    def to_dict(self) -> dict[str, object]:
        return {
            "decision": self.decision.value,
            "reason_codes": list(self.reason_codes),
            "evidence": [{"field": e.field, "value": e.value} for e in self.evidence],
            "policy_version": self.policy_version,
            "user_constraints": self.user_constraints,
        }
