"""Pure unit tests for policy/evaluator.py's evaluate_purchase -- no DB needed,
PolicyContext/PolicySnapshot are hand-built. Covers prompt.md s19 (the exact
worked example) and s20 (deterministic, LLM-proof authorization rules).
"""
from __future__ import annotations

from decimal import Decimal

from agent_commerce.core.result import PolicyResult
from agent_commerce.core.types import PolicyDecision
from agent_commerce.policy import rules
from agent_commerce.policy.evaluator import evaluate_purchase
from agent_commerce.policy.models import PolicyContext, PolicySnapshot


def _snapshot(
    *,
    policy_version: int = 1,
    max_transaction_amount: Decimal = Decimal("5000"),
    daily_spend_limit: Decimal = Decimal("15000"),
    approval_threshold: Decimal = Decimal("2000"),
    allowed_categories: tuple[str, ...] = ("electronics", "clothing", "books"),
    blocked_categories: tuple[str, ...] = (),
    require_approval_for_new_merchant: bool = False,
) -> PolicySnapshot:
    return PolicySnapshot(
        policy_version=policy_version,
        max_transaction_amount=max_transaction_amount,
        daily_spend_limit=daily_spend_limit,
        approval_threshold=approval_threshold,
        allowed_categories=allowed_categories,
        blocked_categories=blocked_categories,
        require_approval_for_new_merchant=require_approval_for_new_merchant,
    )


def _ctx(
    *,
    amount: Decimal,
    category: str | None = "clothing",
    inventory_quantity: int | None = 10,
    is_new_merchant_for_user: bool = False,
    daily_spend_so_far: Decimal = Decimal("0"),
    scopes: tuple[str, ...] = ("payment:request",),
    snapshot: PolicySnapshot | None = None,
) -> PolicyContext:
    return PolicyContext(
        user_id="user-1",
        agent_id="agent-1",
        merchant_id="merchant-1",
        checkout_id="checkout-1",
        amount=amount,
        currency="INR",
        category=category,
        inventory_quantity=inventory_quantity,
        is_new_merchant_for_user=is_new_merchant_for_user,
        daily_spend_so_far=daily_spend_so_far,
        scopes=scopes,
        snapshot=snapshot or _snapshot(),
    )


class TestWorkedExample:
    """prompt.md s19's exact worked example, verified by the lead against
    max_transaction_amount=5000, daily_spend_limit=15000, approval_threshold=2000."""

    def test_1000_allows(self):
        result = evaluate_purchase(_ctx(amount=Decimal("1000")))
        assert result.decision == PolicyDecision.ALLOW

    def test_3000_requires_approval(self):
        result = evaluate_purchase(_ctx(amount=Decimal("3000")))
        assert result.decision == PolicyDecision.REQUIRES_APPROVAL
        assert rules.REASON_ABOVE_APPROVAL_THRESHOLD in result.reason_codes

    def test_6000_denies(self):
        result = evaluate_purchase(_ctx(amount=Decimal("6000")))
        assert result.decision == PolicyDecision.DENY
        assert rules.REASON_ABOVE_MAX_TRANSACTION in result.reason_codes

    def test_full_example_matrix_in_one_pass(self):
        """Regression guard: all three worked-example amounts against the same
        snapshot, asserted together so a future change can't silently break one
        leg while leaving the others green."""
        snapshot = _snapshot(
            max_transaction_amount=Decimal("5000"),
            daily_spend_limit=Decimal("15000"),
            approval_threshold=Decimal("2000"),
        )
        outcomes = {
            amount: evaluate_purchase(_ctx(amount=Decimal(amount), snapshot=snapshot)).decision
            for amount in ("1000", "3000", "6000")
        }
        assert outcomes == {
            "1000": PolicyDecision.ALLOW,
            "3000": PolicyDecision.REQUIRES_APPROVAL,
            "6000": PolicyDecision.DENY,
        }


class TestCategoryRules:
    def test_blocked_category_denies(self):
        snapshot = _snapshot(blocked_categories=("weapons",))
        result = evaluate_purchase(_ctx(amount=Decimal("500"), category="weapons", snapshot=snapshot))
        assert result.decision == PolicyDecision.DENY
        assert rules.REASON_BLOCKED_CATEGORY in result.reason_codes

    def test_category_not_in_allowed_list_denies(self):
        snapshot = _snapshot(allowed_categories=("electronics", "clothing", "books"))
        result = evaluate_purchase(_ctx(amount=Decimal("500"), category="toys", snapshot=snapshot))
        assert result.decision == PolicyDecision.DENY
        assert rules.REASON_CATEGORY_NOT_ALLOWED in result.reason_codes

    def test_allowed_category_passes_through(self):
        result = evaluate_purchase(_ctx(amount=Decimal("500"), category="electronics"))
        assert result.decision == PolicyDecision.ALLOW


class TestDailySpendLimit:
    def test_exceeding_daily_limit_denies(self):
        snapshot = _snapshot(daily_spend_limit=Decimal("15000"))
        result = evaluate_purchase(
            _ctx(amount=Decimal("2000"), daily_spend_so_far=Decimal("14000"), snapshot=snapshot)
        )
        assert result.decision == PolicyDecision.DENY
        assert rules.REASON_ABOVE_DAILY_LIMIT in result.reason_codes

    def test_within_daily_limit_does_not_deny_on_that_basis(self):
        result = evaluate_purchase(_ctx(amount=Decimal("500"), daily_spend_so_far=Decimal("1000")))
        assert rules.REASON_ABOVE_DAILY_LIMIT not in result.reason_codes


class TestNewMerchantRequiresApproval:
    def test_flag_off_does_not_force_approval(self):
        snapshot = _snapshot(require_approval_for_new_merchant=False)
        result = evaluate_purchase(
            _ctx(amount=Decimal("500"), is_new_merchant_for_user=True, snapshot=snapshot)
        )
        assert result.decision == PolicyDecision.ALLOW

    def test_flag_on_with_new_merchant_upgrades_allow_to_requires_approval(self):
        snapshot = _snapshot(require_approval_for_new_merchant=True)
        result = evaluate_purchase(
            _ctx(amount=Decimal("500"), is_new_merchant_for_user=True, snapshot=snapshot)
        )
        assert result.decision == PolicyDecision.REQUIRES_APPROVAL
        assert rules.REASON_NEW_MERCHANT_REQUIRES_APPROVAL in result.reason_codes

    def test_flag_on_with_existing_merchant_does_not_force_approval(self):
        snapshot = _snapshot(require_approval_for_new_merchant=True)
        result = evaluate_purchase(
            _ctx(amount=Decimal("500"), is_new_merchant_for_user=False, snapshot=snapshot)
        )
        assert result.decision == PolicyDecision.ALLOW


class TestMissingScope:
    def test_missing_payment_request_scope_denies(self):
        result = evaluate_purchase(_ctx(amount=Decimal("500"), scopes=()))
        assert result.decision == PolicyDecision.DENY
        assert rules.REASON_MISSING_SCOPE in result.reason_codes

    def test_missing_scope_short_circuits_before_other_rules(self):
        """A missing scope should deny even for an amount that would otherwise
        ALLOW, and it should be the *only* reason code produced."""
        result = evaluate_purchase(_ctx(amount=Decimal("100"), scopes=()))
        assert result.decision == PolicyDecision.DENY
        assert result.reason_codes == (rules.REASON_MISSING_SCOPE,)


class TestInsufficientInventory:
    def test_requested_quantity_exceeds_inventory_denies(self):
        result = evaluate_purchase(
            _ctx(amount=Decimal("500"), inventory_quantity=2), requested_quantity=5
        )
        assert result.decision == PolicyDecision.DENY
        assert rules.REASON_OUT_OF_STOCK in result.reason_codes

    def test_requested_quantity_within_inventory_does_not_deny_on_that_basis(self):
        result = evaluate_purchase(
            _ctx(amount=Decimal("500"), inventory_quantity=10), requested_quantity=2
        )
        assert rules.REASON_OUT_OF_STOCK not in result.reason_codes

    def test_unknown_inventory_does_not_block(self):
        """inventory_quantity=None means "we don't know" (e.g. a live Shopify
        lookup failed to resolve to a specific number) -- must not be treated as
        zero stock."""
        result = evaluate_purchase(_ctx(amount=Decimal("500"), inventory_quantity=None))
        assert rules.REASON_OUT_OF_STOCK not in result.reason_codes


def test_policy_result_carries_policy_version_and_user_constraints():
    snapshot = _snapshot(policy_version=7)
    result = evaluate_purchase(_ctx(amount=Decimal("1000"), snapshot=snapshot))
    assert isinstance(result, PolicyResult)
    assert result.policy_version == 7
    assert result.user_constraints["max_transaction_amount"] == "5000"
    assert result.user_constraints["approval_threshold"] == "2000"
