"""HMAC signature verification shared by Shopify and Razorpay webhook handlers.

Both providers sign webhook bodies with HMAC-SHA256 over the raw request body,
but encode the digest differently (Shopify: base64, Razorpay: hex) -- these
helpers centralize that so shopify/webhooks.py and razorpay/webhooks.py don't
each reimplement constant-time comparison.
"""
from __future__ import annotations

import base64
import hashlib
import hmac


def compute_hmac_sha256_base64(secret: str, body: bytes) -> str:
    digest = hmac.new(secret.encode("utf-8"), body, hashlib.sha256).digest()
    return base64.b64encode(digest).decode("utf-8")


def verify_hmac_sha256_base64(secret: str, body: bytes, signature: str) -> bool:
    """Shopify webhook verification: X-Shopify-Hmac-Sha256 header, base64-encoded."""
    if not secret or not signature:
        return False
    expected = compute_hmac_sha256_base64(secret, body)
    return hmac.compare_digest(expected, signature)


def compute_hmac_sha256_hex(secret: str, body: bytes) -> str:
    return hmac.new(secret.encode("utf-8"), body, hashlib.sha256).hexdigest()


def verify_hmac_sha256_hex(secret: str, body: bytes, signature: str) -> bool:
    """Razorpay webhook/payment verification: hex-encoded HMAC-SHA256."""
    if not secret or not signature:
        return False
    expected = compute_hmac_sha256_hex(secret, body)
    return hmac.compare_digest(expected, signature)
