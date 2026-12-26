"""Pydantic input models for policy evaluation.

These are distinct from db.models.Policy (the persisted, versioned ORM row).
PolicyContext is assembled by policy/engine.py from trusted backend state (never
from LLM output) and handed to policy/evaluator.py.
"""
from __future__ import annotations

from decimal import Decimal

from pydantic import BaseModel, ConfigDict


class PolicySnapshot(BaseModel):
    """The effective limits for one evaluation: the user's active Policy row,
    with any AgentGrant overrides applied (grant overrides may only tighten,
    never loosen -- see policy/engine.py:_merge_grant_overrides)."""

    model_config = ConfigDict(frozen=True)

    policy_version: int
    max_transaction_amount: Decimal
    daily_spend_limit: Decimal
    approval_threshold: Decimal
    allowed_categories: tuple[str, ...]
    blocked_categories: tuple[str, ...]
    require_approval_for_new_merchant: bool


class PolicyContext(BaseModel):
    """Everything the evaluator needs, all sourced from trusted state: the
    checkout row (amount/currency/category) and merchant, never from the agent's
    natural-language request."""

    model_config = ConfigDict(frozen=True)

    user_id: str
    agent_id: str
    merchant_id: str
    checkout_id: str
    amount: Decimal
    currency: str
    category: str | None
    inventory_quantity: int | None
    is_new_merchant_for_user: bool
    daily_spend_so_far: Decimal
    scopes: tuple[str, ...]
    snapshot: PolicySnapshot
