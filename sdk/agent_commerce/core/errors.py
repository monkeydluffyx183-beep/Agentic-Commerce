"""Exception hierarchy for the Agent Commerce SDK.

Route all error handling through these types so API/MCP layers can map them to
consistent HTTP/MCP error responses without inspecting arbitrary exceptions.
"""
from __future__ import annotations


class AgentCommerceError(Exception):
    """Base class for all SDK errors."""

    code: str = "internal_error"

    def __init__(self, message: str, **context: object) -> None:
        super().__init__(message)
        self.message = message
        self.context = context


class NotFoundError(AgentCommerceError):
    code = "not_found"


class ValidationError(AgentCommerceError):
    code = "validation_error"


class AuthorizationError(AgentCommerceError):
    """Raised when a request is authenticated but not permitted (scope, ownership, policy)."""

    code = "authorization_error"


class OwnershipError(AuthorizationError):
    """Raised when a resource does not belong to the requesting user/agent."""

    code = "ownership_error"


class ScopeError(AuthorizationError):
    """Raised when the agent grant lacks a required scope."""

    code = "scope_error"


class PolicyDeniedError(AuthorizationError):
    """Raised when the deterministic policy engine returns DENY."""

    code = "policy_denied"


class ApprovalRequiredError(AgentCommerceError):
    """Raised when an action requires explicit user approval before proceeding."""

    code = "approval_required"


class ApprovalInvalidatedError(AgentCommerceError):
    """Raised when a checkout's state changed since approval was granted."""

    code = "approval_invalidated"


class InvalidStateTransitionError(AgentCommerceError):
    code = "invalid_state_transition"


class IdempotencyConflictError(AgentCommerceError):
    """Raised when a repeated request's payload hash does not match the original."""

    code = "idempotency_conflict"


class ExternalServiceError(AgentCommerceError):
    """Base for errors surfaced by Shopify/Razorpay."""

    code = "external_service_error"


class ShopifyAPIError(ExternalServiceError):
    code = "shopify_api_error"


class ShopifyAuthError(ShopifyAPIError):
    code = "shopify_auth_error"


class ShopifyProtectedDataError(ShopifyAPIError):
    """Shopify refused access to Order/DraftOrder/Customer.

    Distinct from ShopifyAuthError: the token is valid and correctly scoped.
    What is missing is the app's "Protected customer data" approval, which is a
    separate setting -- so the remedy is a dashboard toggle, not new credentials.
    """

    code = "shopify_protected_data_not_approved"


class RazorpayAPIError(ExternalServiceError):
    code = "razorpay_api_error"


class WebhookVerificationError(AgentCommerceError):
    code = "webhook_verification_error"


class ConfigurationError(AgentCommerceError):
    """Raised when required configuration/credentials are missing."""

    code = "configuration_error"


class ToolNotAllowedError(AgentCommerceError):
    """Raised when an agent/LLM attempts to invoke a tool outside the allowlist."""

    code = "tool_not_allowed"


class AgentStepLimitExceededError(AgentCommerceError):
    code = "agent_step_limit_exceeded"
