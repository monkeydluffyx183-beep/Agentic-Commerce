"""Dashboard password hashing (bcrypt). Separate from identity/grants.py's
session-token resolution: this is human-user login, not agent delegation.
"""
from __future__ import annotations

import bcrypt

from agent_commerce.core.errors import AuthorizationError


def hash_password(plain: str) -> str:
    return bcrypt.hashpw(plain.encode("utf-8"), bcrypt.gensalt()).decode("utf-8")


def verify_password(plain: str, hashed: str) -> bool:
    try:
        return bcrypt.checkpw(plain.encode("utf-8"), hashed.encode("utf-8"))
    except ValueError:
        return False


def require_password_match(plain: str, hashed: str | None) -> None:
    if hashed is None or not verify_password(plain, hashed):
        raise AuthorizationError("invalid email or password")
