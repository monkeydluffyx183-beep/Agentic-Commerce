"""Central configuration. Loaded once from environment variables.

Never hardcode credentials. Never silently substitute the configured Ollama
model. See .env.example for the full list of variables.
"""
from __future__ import annotations

import os
from dataclasses import dataclass, field
from functools import lru_cache
from pathlib import Path

from agent_commerce.core.errors import ConfigurationError

try:
    from dotenv import load_dotenv

    # Walk up from the current working directory looking for a .env; this
    # covers running from the repo root (normal case) and from api/ or sdk/
    # (e.g. `cd api && uvicorn ...`). Real environment variables (as set by
    # docker-compose, CI, or the shell) always take precedence -- load_dotenv
    # never overrides an already-set variable.
    _env_path = Path.cwd() / ".env"
    if not _env_path.exists():
        for parent in Path(__file__).resolve().parents:
            candidate = parent / ".env"
            if candidate.exists():
                _env_path = candidate
                break
    load_dotenv(_env_path, override=False)
except ImportError:  # pragma: no cover -- python-dotenv is a transitive dep; degrade gracefully
    pass

REQUIRED_OLLAMA_MODEL = "qwen2.5:7b"


def _env(name: str, default: str | None = None) -> str | None:
    return os.environ.get(name, default)


def _env_int(name: str, default: int) -> int:
    raw = os.environ.get(name)
    return int(raw) if raw else default


def _env_bool(name: str, default: bool) -> bool:
    raw = os.environ.get(name)
    if raw is None:
        return default
    return raw.strip().lower() in {"1", "true", "yes", "on"}


@dataclass(frozen=True, slots=True)
class ShopifyConfig:
    shop_domain: str | None = field(default_factory=lambda: _env("SHOPIFY_SHOP_DOMAIN"))
    api_key: str | None = field(default_factory=lambda: _env("SHOPIFY_API_KEY"))
    api_secret: str | None = field(default_factory=lambda: _env("SHOPIFY_API_SECRET"))
    # App credentials used to MINT an access token at runtime
    # (shopify/tokens.py). Shopify stopped issuing non-expiring tokens for
    # custom apps in January 2026 -- every token now lasts ~24h, so a pasted
    # SHOPIFY_ACCESS_TOKEN dies overnight. With these set the app refreshes
    # its own token and never needs one in .env.
    #
    # SHOPIFY_API_KEY/SHOPIFY_API_SECRET are accepted as aliases: Shopify's
    # own dashboard labels these "Client ID"/"Client secret", and both naming
    # conventions are in circulation.
    client_id: str | None = field(
        default_factory=lambda: _env("SHOPIFY_CLIENT_ID") or _env("SHOPIFY_API_KEY")
    )
    client_secret: str | None = field(
        default_factory=lambda: _env("SHOPIFY_CLIENT_SECRET") or _env("SHOPIFY_API_SECRET")
    )
    # Optional. When unset, a token is minted from client_id/client_secret on
    # demand. When set, it is used verbatim and never refreshed -- useful to
    # pin a specific token, but it will expire.
    access_token: str | None = field(default_factory=lambda: _env("SHOPIFY_ACCESS_TOKEN"))
    webhook_secret: str | None = field(default_factory=lambda: _env("SHOPIFY_WEBHOOK_SECRET"))
    # Pinned to a version Shopify still serves. Requesting a version past its
    # support window does NOT error -- Shopify silently serves the oldest
    # supported one instead, so the app can be running a schema it never asked
    # for (observed: requesting 2025-01 was answered by 2025-10, per the
    # X-Shopify-API-Version response header). Bump deliberately.
    api_version: str = field(default_factory=lambda: _env("SHOPIFY_API_VERSION", "2026-01") or "2026-01")
    scopes: str = field(
        default_factory=lambda: _env(
            "SHOPIFY_SCOPES",
            "read_products,read_inventory,read_orders,write_draft_orders,read_customers",
        )
        or ""
    )
    # Optional: only needed if mirroring pre-checkout carts into a real Shopify
    # Storefront cart. Admin API (access_token above) is the primary/required
    # integration -- see shopify/client.py module docstring for the boundary.
    storefront_access_token: str | None = field(
        default_factory=lambda: _env("SHOPIFY_STOREFRONT_ACCESS_TOKEN")
    )

    @property
    def can_mint_token(self) -> bool:
        """True when shopify/tokens.py can obtain a token itself."""
        return bool(self.shop_domain and self.client_id and self.client_secret)

    @property
    def is_configured(self) -> bool:
        """Real Shopify is available when we either hold a token or can mint
        one. Without either, shopify/factory.py falls back to the demo
        catalog."""
        return bool(self.shop_domain) and bool(self.access_token or self.can_mint_token)

    @property
    def storefront_configured(self) -> bool:
        return bool(self.shop_domain and self.storefront_access_token)


@dataclass(frozen=True, slots=True)
class RazorpayConfig:
    key_id: str | None = field(default_factory=lambda: _env("RAZORPAY_KEY_ID"))
    key_secret: str | None = field(default_factory=lambda: _env("RAZORPAY_KEY_SECRET"))
    webhook_secret: str | None = field(default_factory=lambda: _env("RAZORPAY_WEBHOOK_SECRET"))

    @property
    def is_configured(self) -> bool:
        return bool(self.key_id and self.key_secret)


@dataclass(frozen=True, slots=True)
class GroqConfig:
    """Optional alternative LLM provider, selectable per-chat-request from
    the frontend (api/app/routes/chat.py's `provider` field) alongside
    Ollama -- unlike OllamaConfig, there is deliberately no hard-coded
    required model here: the "never silently substitute" invariant on
    Ollama exists to stop a *default* model from drifting; picking Groq is
    always an explicit user choice, not a silent substitution, so locking
    it to one model would defeat the point of offering a choice."""

    api_key: str | None = field(default_factory=lambda: _env("GROQ_API_KEY"))
    base_url: str = field(
        default_factory=lambda: _env("GROQ_BASE_URL", "https://api.groq.com/openai/v1")
        or "https://api.groq.com/openai/v1"
    )
    model: str | None = field(default_factory=lambda: _env("GROQ_MODEL"))

    @property
    def is_configured(self) -> bool:
        return bool(self.api_key and self.model)


@dataclass(frozen=True, slots=True)
class OllamaConfig:
    base_url: str = field(default_factory=lambda: _env("OLLAMA_BASE_URL", "http://localhost:11434") or "http://localhost:11434")
    model: str = field(default_factory=lambda: _env("OLLAMA_MODEL", REQUIRED_OLLAMA_MODEL) or REQUIRED_OLLAMA_MODEL)

    def __post_init__(self) -> None:
        if self.model != REQUIRED_OLLAMA_MODEL:
            raise ConfigurationError(
                f"OLLAMA_MODEL must be exactly '{REQUIRED_OLLAMA_MODEL}', got '{self.model}'. "
                "Never silently substitute another model.",
                configured_model=self.model,
            )


def _env_float(name: str, default: float) -> float:
    raw = os.environ.get(name)
    return float(raw) if raw else default


@dataclass(frozen=True, slots=True)
class SupportConfig:
    """Customer-support agent (support/ package) thresholds.

    Ported from the customer_support_agent project's decision policy: below
    `confidence_threshold` intent confidence (or below the retrieval
    similarity floor) the workflow ESCALATEs to a human instead of risking an
    inaccurate automated reply. The retrieval floor is lower than that
    project's dense-embedding 0.25 because this port's sparse TF-IDF cosine
    scores run smaller for short messages -- same gating idea, recalibrated
    for the scorer actually in use."""

    confidence_threshold: float = field(default_factory=lambda: _env_float("SUPPORT_CONFIDENCE_THRESHOLD", 0.40))
    retrieval_threshold: float = field(default_factory=lambda: _env_float("SUPPORT_RETRIEVAL_THRESHOLD", 0.10))


@dataclass(frozen=True, slots=True)
class AppConfig:
    database_url: str = field(
        default_factory=lambda: _env(
            "DATABASE_URL", "postgresql+psycopg://postgres:postgres@localhost:5432/agent_commerce"
        )
        or ""
    )
    secret_key: str = field(default_factory=lambda: _env("APP_SECRET_KEY", "dev-insecure-secret-change-me") or "")
    environment: str = field(default_factory=lambda: _env("APP_ENV", "development") or "development")
    max_agent_steps: int = field(default_factory=lambda: _env_int("MAX_AGENT_STEPS", 10))
    approval_ttl_seconds: int = field(default_factory=lambda: _env_int("APPROVAL_TTL_SECONDS", 900))
    checkout_ttl_seconds: int = field(default_factory=lambda: _env_int("CHECKOUT_TTL_SECONDS", 1800))
    cors_origins: str = field(default_factory=lambda: _env("CORS_ORIGINS", "http://localhost:3000") or "")

    shopify: ShopifyConfig = field(default_factory=ShopifyConfig)
    razorpay: RazorpayConfig = field(default_factory=RazorpayConfig)
    ollama: OllamaConfig = field(default_factory=OllamaConfig)
    groq: GroqConfig = field(default_factory=GroqConfig)
    support: SupportConfig = field(default_factory=SupportConfig)

    @property
    def is_production(self) -> bool:
        return self.environment == "production"


@lru_cache(maxsize=1)
def get_config() -> AppConfig:
    return AppConfig()


def reset_config_cache() -> None:
    """Test helper: clear the cached config so env var changes take effect."""
    get_config.cache_clear()
