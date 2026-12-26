"""Unit tests for commerce/fingerprint.py (prompt.md s21): the checkout
fingerprint must be order-independent over line items, and must change
whenever any commerce fact it pins (price/quantity/merchant/currency/total)
changes -- this is what makes stale-checkout invalidation deterministic.
"""
from __future__ import annotations

from decimal import Decimal

from agent_commerce.commerce.fingerprint import compute_checkout_fingerprint


def _line(variant_id: str, product_id: str = "prod-1", quantity: int = 1, unit_price: str = "100") -> dict:
    return {"variant_id": variant_id, "product_id": product_id, "quantity": quantity, "unit_price": unit_price}


def test_same_line_items_different_order_produce_same_fingerprint():
    lines_a = [_line("variant-a"), _line("variant-b")]
    lines_b = [_line("variant-b"), _line("variant-a")]

    fp_a = compute_checkout_fingerprint(
        merchant_id="merchant-1", currency="INR", total_amount=Decimal("200"), line_items=lines_a
    )
    fp_b = compute_checkout_fingerprint(
        merchant_id="merchant-1", currency="INR", total_amount=Decimal("200"), line_items=lines_b
    )
    assert fp_a == fp_b


def test_changing_quantity_changes_fingerprint():
    base = compute_checkout_fingerprint(
        merchant_id="merchant-1", currency="INR", total_amount=Decimal("100"),
        line_items=[_line("variant-a", quantity=1)],
    )
    changed = compute_checkout_fingerprint(
        merchant_id="merchant-1", currency="INR", total_amount=Decimal("200"),
        line_items=[_line("variant-a", quantity=2)],
    )
    assert base != changed


def test_changing_price_changes_fingerprint():
    base = compute_checkout_fingerprint(
        merchant_id="merchant-1", currency="INR", total_amount=Decimal("4999"),
        line_items=[_line("variant-a", unit_price="4999")],
    )
    changed = compute_checkout_fingerprint(
        merchant_id="merchant-1", currency="INR", total_amount=Decimal("5499"),
        line_items=[_line("variant-a", unit_price="5499")],
    )
    assert base != changed


def test_changing_merchant_id_changes_fingerprint():
    lines = [_line("variant-a")]
    fp_a = compute_checkout_fingerprint(
        merchant_id="merchant-1", currency="INR", total_amount=Decimal("100"), line_items=lines
    )
    fp_b = compute_checkout_fingerprint(
        merchant_id="merchant-2", currency="INR", total_amount=Decimal("100"), line_items=lines
    )
    assert fp_a != fp_b


def test_changing_currency_changes_fingerprint():
    lines = [_line("variant-a")]
    fp_inr = compute_checkout_fingerprint(
        merchant_id="merchant-1", currency="INR", total_amount=Decimal("100"), line_items=lines
    )
    fp_usd = compute_checkout_fingerprint(
        merchant_id="merchant-1", currency="USD", total_amount=Decimal("100"), line_items=lines
    )
    assert fp_inr != fp_usd


def test_identical_inputs_produce_identical_fingerprint_deterministically():
    lines = [_line("variant-a"), _line("variant-b", quantity=3)]
    fp1 = compute_checkout_fingerprint(
        merchant_id="merchant-1", currency="INR", total_amount=Decimal("400"), line_items=lines
    )
    fp2 = compute_checkout_fingerprint(
        merchant_id="merchant-1", currency="INR", total_amount=Decimal("400"), line_items=lines
    )
    assert fp1 == fp2


def test_fingerprint_is_a_sha256_hex_digest():
    fp = compute_checkout_fingerprint(
        merchant_id="merchant-1", currency="INR", total_amount=Decimal("100"), line_items=[_line("variant-a")]
    )
    assert isinstance(fp, str)
    assert len(fp) == 64
    assert all(c in "0123456789abcdef" for c in fp)


def test_adding_a_line_item_changes_fingerprint():
    single = compute_checkout_fingerprint(
        merchant_id="merchant-1", currency="INR", total_amount=Decimal("100"), line_items=[_line("variant-a")]
    )
    double = compute_checkout_fingerprint(
        merchant_id="merchant-1", currency="INR", total_amount=Decimal("200"),
        line_items=[_line("variant-a"), _line("variant-b")],
    )
    assert single != double
