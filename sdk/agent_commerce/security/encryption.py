"""Symmetric encryption for merchant credentials at rest (Shopify access token,
Razorpay key secret -- the `*_encrypted` columns on db.models.Merchant).

Uses Fernet (AES-128-CBC + HMAC, from the `cryptography` package already
present as a transitive dependency of `mcp`). The key is derived once from
AppConfig.secret_key via SHA-256 -- the same secret that signs dashboard
session cookies, so there is exactly one secret to rotate/manage, not two.

This is NOT a substitute for a real secrets manager in production; it is the
minimum bar for "not plaintext in the database" during development. Rotating
APP_SECRET_KEY invalidates every encrypted credential -- merchants would need
to reconnect. Route all merchant credential storage through here rather than
writing to *_encrypted columns directly, so this rotation constraint stays
visible in exactly one place.
"""
from __future__ import annotations

import base64
import hashlib

from cryptography.fernet import Fernet, InvalidToken

from agent_commerce.core.errors import ConfigurationError


def _derive_fernet_key(secret_key: str) -> bytes:
    digest = hashlib.sha256(secret_key.encode("utf-8")).digest()
    return base64.urlsafe_b64encode(digest)


def encrypt_credential(plaintext: str, *, secret_key: str) -> str:
    fernet = Fernet(_derive_fernet_key(secret_key))
    return fernet.encrypt(plaintext.encode("utf-8")).decode("utf-8")


def decrypt_credential(ciphertext: str, *, secret_key: str) -> str:
    fernet = Fernet(_derive_fernet_key(secret_key))
    try:
        return fernet.decrypt(ciphertext.encode("utf-8")).decode("utf-8")
    except InvalidToken as exc:
        raise ConfigurationError(
            "stored credential could not be decrypted -- APP_SECRET_KEY may have "
            "changed since it was encrypted; the merchant must reconnect"
        ) from exc
