"""Agent Commerce SDK.

    from agent_commerce import AgentCommerce

Importing this package applies one process-wide fix: on Windows, psycopg's
async mode requires SelectorEventLoop, but Python defaults to ProactorEventLoop.
Every entrypoint (FastAPI app, MCP server, pytest, scripts) imports
agent_commerce first, so this is the single place to set the policy rather than
repeating it in each entrypoint.
"""
from __future__ import annotations

import asyncio
import sys

if sys.platform == "win32":
    asyncio.set_event_loop_policy(asyncio.WindowsSelectorEventLoopPolicy())

from agent_commerce.client import AgentCommerce  # noqa: E402

__all__ = ["AgentCommerce"]
