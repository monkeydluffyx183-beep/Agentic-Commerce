"""Unit tests for security/idempotency.py (prompt.md s53): a repeated call with
the same (scope, key, request_hash) must replay the stored response without
re-executing the wrapped block; the same key with a different request_hash must
raise IdempotencyConflictError.
"""
from __future__ import annotations

import pytest
from agent_commerce.core.errors import IdempotencyConflictError
from agent_commerce.security.idempotency import hash_payload, idempotent


@pytest.mark.asyncio
async def test_same_key_and_hash_replays_without_reexecuting(db_session):
    counter = {"calls": 0}

    async def do_work():
        async with idempotent(db_session, scope="test-scope", key="key-1", request_hash="hash-a") as handle:
            if handle.is_replay:
                return handle.response_snapshot
            counter["calls"] += 1
            result = {"value": counter["calls"]}
            handle.response_snapshot = result
            return result

    first = await do_work()
    second = await do_work()

    assert counter["calls"] == 1
    assert first == {"value": 1}
    assert second == {"value": 1}  # replayed, not a fresh execution


@pytest.mark.asyncio
async def test_same_key_different_hash_raises_conflict(db_session):
    async with idempotent(db_session, scope="test-scope", key="key-2", request_hash="hash-a") as handle:
        handle.response_snapshot = {"ok": True}

    with pytest.raises(IdempotencyConflictError):
        async with idempotent(db_session, scope="test-scope", key="key-2", request_hash="hash-b") as handle:
            handle.response_snapshot = {"ok": True}


@pytest.mark.asyncio
async def test_different_scopes_do_not_collide_on_same_key(db_session):
    counter = {"scope_a": 0, "scope_b": 0}

    async with idempotent(db_session, scope="scope-a", key="shared-key", request_hash="hash-x") as handle:
        counter["scope_a"] += 1
        handle.response_snapshot = {"scope": "a"}

    async with idempotent(db_session, scope="scope-b", key="shared-key", request_hash="hash-x") as handle:
        counter["scope_b"] += 1
        handle.response_snapshot = {"scope": "b"}

    assert counter == {"scope_a": 1, "scope_b": 1}


def test_hash_payload_is_deterministic_and_order_independent_for_dict_keys():
    payload_a = {"checkout_id": "c1", "fingerprint": "f1"}
    payload_b = {"fingerprint": "f1", "checkout_id": "c1"}
    assert hash_payload(payload_a) == hash_payload(payload_b)


def test_hash_payload_changes_when_value_changes():
    h1 = hash_payload({"checkout_id": "c1", "fingerprint": "f1"})
    h2 = hash_payload({"checkout_id": "c1", "fingerprint": "f2"})
    assert h1 != h2
