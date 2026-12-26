"""Backend entrypoint. On Windows, use this instead of calling `uvicorn` directly.

Why this file exists: psycopg's async mode cannot run on Windows'
ProactorEventLoop -- it raises `InterfaceError: Psycopg cannot use the
'ProactorEventLoop' to run in async mode` on the first database connection.

Setting `asyncio.set_event_loop_policy(WindowsSelectorEventLoopPolicy())` is NOT
sufficient here, and that is worth spelling out because it is the obvious fix
that silently does nothing: uvicorn >= 0.36 builds its loop via
`asyncio.run(..., loop_factory=config.get_loop_factory())`, and
`uvicorn/loops/asyncio.py:asyncio_loop_factory` hardcodes `ProactorEventLoop` on
win32. An explicit `loop_factory` bypasses the event-loop *policy* entirely, so
the policy is never consulted.

`Config.get_loop_factory()` does, however, fall through to
`import_from_string(self.loop)` for any `loop=` value it doesn't recognize --
that is the supported extension point, and `selector_loop_factory` below plugs
into it.

Usage:
    python run_api.py                 # port 8000
    python run_api.py --reload        # auto-reload on code changes
    python run_api.py --port 9000

On Linux/macOS the default loop is already psycopg-compatible; this script works
there unchanged.
"""
from __future__ import annotations

import argparse
import asyncio
import sys


def selector_event_loop() -> asyncio.AbstractEventLoop:
    """The event loop factory uvicorn hands to `asyncio.Runner`.

    Contract detail worth pinning down, because guessing it wrong fails in two
    confusing ways: for a custom `loop="module:attr"` value,
    `uvicorn.Config.get_loop_factory()` **returns the imported symbol directly**
    and never calls it (unlike its built-in loop names, which it invokes with
    `use_subprocess=...`). So this symbol must itself be the zero-argument
    factory that builds a loop:

      - returning the `SelectorEventLoop` *class* from a wrapper =>
        `TypeError: BaseEventLoop.create_task() missing 1 required positional
        argument: 'coro'` (Runner treats the class object as the loop).
      - returning a *lambda* from a wrapper =>
        `AttributeError: 'function' object has no attribute 'run_until_complete'`
        (Runner treats the function as the loop).
    """
    return asyncio.SelectorEventLoop()


def main() -> None:
    parser = argparse.ArgumentParser(description="Run the Agent Commerce API + MCP server")
    parser.add_argument("--host", default="0.0.0.0")
    parser.add_argument("--port", type=int, default=8000)
    parser.add_argument("--reload", action="store_true", help="auto-reload on code changes")
    parser.add_argument("--log-level", default="info")
    args = parser.parse_args()

    import uvicorn

    uvicorn.run(
        "api.app.main:app",
        host=args.host,
        port=args.port,
        reload=args.reload,
        log_level=args.log_level,
        loop="run_api:selector_event_loop" if sys.platform == "win32" else "auto",
    )


if __name__ == "__main__":
    main()
