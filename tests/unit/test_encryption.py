"""Unit tests for security/encryption.py -- the Fernet wrapper protecting
Merchant.*_encrypted columns (Shopify access token, Razorpay key secret) at
rest. No test in this repo currently covers this module directly.
"""
from __future__ import annotations

import pytest

from agent_commerce.core.errors import ConfigurationError
from agent_commerce.security.encryption import decrypt_credential, encrypt_credential


def test_round_trips_plaintext():
    secret_key = "test-secret-key-1"
    ciphertext = encrypt_credential("shpat_realtoken123", secret_key=secret_key)
    assert ciphertext != "shpat_realtoken123"  # never stored in plaintext
    assert decrypt_credential(ciphertext, secret_key=secret_key) == "shpat_realtoken123"


def test_different_secret_keys_produce_different_ciphertext():
    plaintext = "rzp_test_secret_abc"
    c1 = encrypt_credential(plaintext, secret_key="key-one")
    c2 = encrypt_credential(plaintext, secret_key="key-two")
    assert c1 != c2


def test_decrypt_with_wrong_secret_key_raises_configuration_error():
    ciphertext = encrypt_credential("some-credential", secret_key="original-key")
    with pytest.raises(ConfigurationError):
        decrypt_credential(ciphertext, secret_key="rotated-key")


def test_decrypt_garbage_raises_configuration_error():
    with pytest.raises(ConfigurationError):
        decrypt_credential("not-a-real-fernet-token", secret_key="any-key")
