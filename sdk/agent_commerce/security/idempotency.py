"""Generic idempotency helper backed by db.models.IdempotencyRecord.

Used anywhere a mutating operation must not be double-applied if the caller
(or a retried webhook/agent step) repeats the same request: checkout payment
execution, approval execution, transaction reconciliation (prompt.md s53).

Usage:

    async with idempotent(session, scope="complete_checkout", key=checkout_id,
                           request_hash=fingerprint) as record:
        if record.is_replay:
            return record.response_snapshot
        result = await do_the_mutating_thing()
        record.response_snapshot = result
"""
from __future__ import annotations

import hashlib
import json
from contextlib import asynccontextmanager
from dataclasses import dataclass

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from agent_commerce.core.errors import IdempotencyConflictError
from agent_commerce.db.models import IdempotencyRecord


def hash_payload(payload: object) -> str:
    """Stable SHA-256 hash of a JSON-serializable payload, used both for the
    idempotency ledger and for checkout fingerprints."""
    canonical = json.dumps(payload, sort_keys=True, default=str, separators=(",", ":"))
    return hashlib.sha256(canonical.encode("utf-8")).hexdigest()


@dataclass
class IdempotencyHandle:
    record: IdempotencyRecord
    is_replay: bool
    response_snapshot: object | None = None


@asynccontextmanager
async def idempotent(session: AsyncSession, *, scope: str, key: str, request_hash: str):
    """Yields an IdempotencyHandle. Caller must set `.response_snapshot` and the
    context manager persists it on exit if this was not a replay.

    Raises IdempotencyConflictError if the same (scope, key) was previously used
    with a *different* request payload -- that indicates a bug or a client
    reusing an idempotency key for a different operation, not a safe retry.
    """
    existing = await session.scalar(
        select(IdempotencyRecord).where(
            IdempotencyRecord.scope == scope, IdempotencyRecord.idempotency_key == key
        )
    )
    if existing is not None:
        if existing.request_hash != request_hash:
            raise IdempotencyConflictError(
                f"idempotency key {key!r} in scope {scope!r} was already used with a different request",
                scope=scope,
                key=key,
            )
        handle = IdempotencyHandle(record=existing, is_replay=True, response_snapshot=existing.response_snapshot)
        yield handle
        return

    record = IdempotencyRecord(scope=scope, idempotency_key=key, request_hash=request_hash)
    handle = IdempotencyHandle(record=record, is_replay=False)
    yield handle
    record.response_snapshot = handle.response_snapshot
    session.add(record)
    await session.flush()
