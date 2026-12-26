"""FastAPI application: REST control plane for the dashboard + the unified MCP
server mounted at /mcp in the same process (prompt.md s62/s63).

Lifespan: the MCP server's streamable-HTTP transport needs its
`session_manager.run()` active for the life of the app. Starlette does NOT
propagate lifespan events into a mounted sub-application, so this app's own
lifespan must enter it explicitly -- see mcp/server.py's module docstring.
Skipping that makes every /mcp request fail with "Task group is not initialized".

Route ordering matters: the MCP ASGI app is mounted at "/" (its internal route
is exactly "/mcp"), which matches every path. Starlette matches routes in
registration order, so all /api/* routers and the health check are registered
BEFORE the mount, and the mount acts as the final catch-all.
"""
from __future__ import annotations

import contextlib

from agent_commerce.config import get_config
from agent_commerce.core.errors import (
    AgentCommerceError,
    ApprovalInvalidatedError,
    ApprovalRequiredError,
    AuthorizationError,
    ConfigurationError,
    ExternalServiceError,
    IdempotencyConflictError,
    InvalidStateTransitionError,
    NotFoundError,
    ToolNotAllowedError,
    ValidationError,
    WebhookVerificationError,
)
from agent_commerce.mcp.server import build_mcp_server, create_mcp_asgi_app
from fastapi import FastAPI, Request
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import JSONResponse

from api.app.routes import (
    agents,
    approvals,
    audit,
    auth,
    chat,
    growth,
    merchants,
    policies,
    support,
    transactions,
    webhooks,
)

# Built once at import time: create_mcp_asgi_app() is what actually constructs
# the server's session_manager, so it must run before the lifespan tries to
# enter it.
_mcp_server = build_mcp_server()
_mcp_asgi_app = create_mcp_asgi_app(_mcp_server, path="/mcp")


@contextlib.asynccontextmanager
async def lifespan(app: FastAPI):
    async with _mcp_server.session_manager.run():
        yield


def _error_body(exc: AgentCommerceError) -> dict:
    return {"error": exc.code, "message": exc.message, **{k: str(v) for k, v in exc.context.items()}}


# Status mapping per docs/API_CONTRACT.md "Error shape". Order matters: the most
# specific subclasses must be checked before their base classes.
_STATUS_BY_TYPE: tuple[tuple[type[AgentCommerceError], int], ...] = (
    (NotFoundError, 404),
    (ValidationError, 422),
    (AuthorizationError, 403),  # covers OwnershipError/ScopeError/PolicyDeniedError
    (ApprovalInvalidatedError, 409),
    (ApprovalRequiredError, 409),
    (InvalidStateTransitionError, 409),
    (IdempotencyConflictError, 409),
    (ConfigurationError, 503),
    # A tool outside the allowlist is a rejected request, not a server fault --
    # returning 500 here made a blocked `execute_raw_sql` attempt look like a
    # crash instead of the deliberate denial it is (prompt.md s33).
    (ToolNotAllowedError, 403),
    (WebhookVerificationError, 401),
    # Shopify/Razorpay failing (or refusing us, e.g. an unapproved DraftOrder
    # scope) is an upstream problem, not a bug in this service: 502 tells the
    # caller retrying the same request verbatim may well work later.
    (ExternalServiceError, 502),
)


def _status_for(exc: AgentCommerceError) -> int:
    for exc_type, status in _STATUS_BY_TYPE:
        if isinstance(exc, exc_type):
            return status
    return 500


def create_app() -> FastAPI:
    config = get_config()

    app = FastAPI(
        title="Agent Commerce SDK",
        description=(
            "Control plane unifying Shopify commerce, Razorpay payments, and AI-agent "
            "access via MCP under explicit delegated authorization and deterministic policy."
        ),
        version="0.1.0",
        lifespan=lifespan,
    )

    app.add_middleware(
        CORSMiddleware,
        allow_origins=[o.strip() for o in config.cors_origins.split(",") if o.strip()],
        allow_credentials=True,  # required: the dashboard authenticates via the acs_session cookie
        allow_methods=["*"],
        allow_headers=["*"],
    )

    @app.exception_handler(AgentCommerceError)
    async def agent_commerce_error_handler(_request: Request, exc: AgentCommerceError):
        return JSONResponse(status_code=_status_for(exc), content=_error_body(exc))

    @app.get("/api/health")
    async def health():
        return {
            "status": "ok",
            "shopify_configured": config.shopify.is_configured,
            "razorpay_configured": config.razorpay.is_configured,
            "ollama_model": config.ollama.model,
        }

    app.include_router(auth.router, prefix="/api/auth", tags=["auth"])
    app.include_router(merchants.router, prefix="/api/merchants", tags=["merchants"])
    app.include_router(agents.router, prefix="/api/agents", tags=["agents"])
    app.include_router(agents.grants_router, prefix="/api/grants", tags=["agents"])
    app.include_router(chat.router, prefix="/api/chat", tags=["chat"])
    app.include_router(policies.router, prefix="/api/policies", tags=["policies"])
    app.include_router(approvals.router, prefix="/api/approvals", tags=["approvals"])
    app.include_router(transactions.router, prefix="/api/transactions", tags=["transactions"])
    app.include_router(audit.router, prefix="/api/audit", tags=["audit"])
    app.include_router(growth.router, prefix="/api/growth", tags=["growth"])
    app.include_router(support.router, prefix="/api/support", tags=["support"])
    app.include_router(webhooks.router, prefix="/api/webhooks", tags=["webhooks"])

    # Catch-all LAST: serves the real MCP streamable-HTTP transport at /mcp.
    app.mount("/", _mcp_asgi_app)

    return app


app = create_app()
