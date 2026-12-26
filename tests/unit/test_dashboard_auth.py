"""Unit tests for identity/auth.py -- bcrypt password hashing for dashboard
(human user) login. Distinct from agent bearer-token resolution
(identity/grants.py), which has its own coverage elsewhere. No test in this
repo currently covers this module directly.
"""
from __future__ import annotations

import pytest

from agent_commerce.core.errors import AuthorizationError
from agent_commerce.identity.auth import hash_password, require_password_match, verify_password


def test_hash_password_never_returns_the_plaintext():
    hashed = hash_password("correct-horse-battery-staple")
    assert hashed != "correct-horse-battery-staple"
    assert verify_password("correct-horse-battery-staple", hashed)


def test_verify_password_rejects_wrong_password():
    hashed = hash_password("correct-password")
    assert verify_password("wrong-password", hashed) is False


def test_verify_password_returns_false_for_malformed_hash_instead_of_raising():
    assert verify_password("anything", "not-a-real-bcrypt-hash") is False


def test_require_password_match_raises_on_mismatch():
    hashed = hash_password("secret123")
    with pytest.raises(AuthorizationError):
        require_password_match("wrong", hashed)


def test_require_password_match_raises_when_hashed_is_none():
    with pytest.raises(AuthorizationError):
        require_password_match("anything", None)


def test_require_password_match_succeeds_silently_on_correct_password():
    hashed = hash_password("secret123")
    require_password_match("secret123", hashed)  # must not raise
