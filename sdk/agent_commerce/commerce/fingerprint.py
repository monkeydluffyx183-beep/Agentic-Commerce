"""Checkout fingerprinting (prompt.md s21).

A fingerprint pins the exact commerce facts an approval was granted against:
product/variant ids, quantities, merchant, currency, and total. If any of these
change before payment, recomputing the fingerprint yields a different hash and
the approval must be invalidated -- see commerce/checkout.py:verify_fingerprint.
"""
from __future__ import annotations

from decimal import Decimal

from agent_commerce.core.types import money_str
from agent_commerce.security.idempotency import hash_payload


def compute_checkout_fingerprint(
    *,
    merchant_id: str,
    currency: str,
    total_amount: Decimal,
    line_items: list[dict],
) -> str:
    """line_items: list of {"variant_id": str, "product_id": str, "quantity": int,
    "unit_price": Decimal|str}. Order-independent: sorted by variant_id so
    reordering lines in storage never produces a spurious fingerprint change.

    Every monetary value is rendered via core.types.money_str (quantized to 2
    places) before hashing -- see that function's docstring for why: without
    it, the exact same real-world checkout could hash differently depending
    on incidental ORM refresh timing, spuriously invalidating approvals with
    no actual price change. Confirmed by direct reproduction against a real
    Postgres round-trip.
    """
    normalized_lines = sorted(
        (
            {
                "variant_id": item["variant_id"],
                "product_id": item.get("product_id", ""),
                "quantity": int(item["quantity"]),
                "unit_price": money_str(item["unit_price"]),
            }
            for item in line_items
        ),
        key=lambda x: x["variant_id"],
    )
    payload = {
        "merchant_id": merchant_id,
        "currency": currency,
        "total_amount": money_str(total_amount),
        "line_items": normalized_lines,
    }
    return hash_payload(payload)
