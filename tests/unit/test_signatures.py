"""Unit tests for security/signatures.py -- the shared HMAC-SHA256 helpers
backing both Shopify (base64) and Razorpay (hex) webhook/payment signature
verification. Previously only exercised indirectly (Razorpay hex path via
tests/unit/test_webhook_idempotency.py and tests/razorpay/); the Shopify
base64 path had no direct coverage at all.
"""
from __future__ import annotations

from agent_commerce.security.signatures import (
    compute_hmac_sha256_base64,
    compute_hmac_sha256_hex,
    verify_hmac_sha256_base64,
    verify_hmac_sha256_hex,
)


def test_base64_signature_round_trips():
    secret = "shopify-webhook-secret"
    body = b'{"id": 123, "line_items": []}'
    signature = compute_hmac_sha256_base64(secret, body)
    assert verify_hmac_sha256_base64(secret, body, signature) is True


def test_base64_signature_rejects_wrong_secret():
    body = b'{"id": 123}'
    signature = compute_hmac_sha256_base64("correct-secret", body)
    assert verify_hmac_sha256_base64("wrong-secret", body, signature) is False


def test_base64_signature_rejects_tampered_body():
    secret = "shopify-webhook-secret"
    signature = compute_hmac_sha256_base64(secret, b'{"id": 123}')
    assert verify_hmac_sha256_base64(secret, b'{"id": 999}', signature) is False


def test_base64_signature_rejects_missing_signature():
    assert verify_hmac_sha256_base64("secret", b"body", "") is False
    assert verify_hmac_sha256_base64("secret", b"body", None) is False


def test_base64_signature_rejects_missing_secret():
    signature = compute_hmac_sha256_base64("real-secret", b"body")
    assert verify_hmac_sha256_base64("", b"body", signature) is False
    assert verify_hmac_sha256_base64(None, b"body", signature) is False


def test_hex_signature_round_trips():
    secret = "razorpay-webhook-secret"
    body = b'{"event": "payment.captured"}'
    signature = compute_hmac_sha256_hex(secret, body)
    assert verify_hmac_sha256_hex(secret, body, signature) is True


def test_hex_signature_rejects_wrong_secret():
    body = b'{"event": "payment.captured"}'
    signature = compute_hmac_sha256_hex("correct-secret", body)
    assert verify_hmac_sha256_hex("wrong-secret", body, signature) is False


def test_hex_signature_rejects_tampered_body():
    secret = "razorpay-webhook-secret"
    signature = compute_hmac_sha256_hex(secret, b'{"amount": 100}')
    assert verify_hmac_sha256_hex(secret, b'{"amount": 999999}', signature) is False


def test_hex_signature_rejects_missing_signature():
    assert verify_hmac_sha256_hex("secret", b"body", "") is False
    assert verify_hmac_sha256_hex("secret", b"body", None) is False


def test_base64_and_hex_encodings_are_distinct_for_the_same_input():
    secret = "same-secret"
    body = b"same-body"
    assert compute_hmac_sha256_base64(secret, body) != compute_hmac_sha256_hex(secret, body)
