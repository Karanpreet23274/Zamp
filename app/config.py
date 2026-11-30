"""Settings loaded from environment variables (and a git-ignored .env file in development)."""
from __future__ import annotations

import logging
import secrets
from decimal import Decimal
from functools import lru_cache
from pathlib import Path
from typing import Literal
from urllib.parse import parse_qsl, urlencode, urlsplit, urlunsplit

from pydantic import SecretStr, model_validator
from pydantic_settings import BaseSettings, SettingsConfigDict

ROOT = Path(__file__).resolve().parents[1]
log = logging.getLogger("invoice_agent")


def normalize_db_url(url: str) -> str:
    """Accept a plain Postgres URL (as Neon/Render give it) and adapt it for asyncpg."""
    if url.startswith(("postgres://", "postgresql://")):
        parts = urlsplit(url)
        query = dict(parse_qsl(parts.query))
        sslmode = query.pop("sslmode", None)
        query.pop("channel_binding", None)  # not supported by asyncpg
        if sslmode and "ssl" not in query:
            query["ssl"] = sslmode
        url = urlunsplit(("postgresql+asyncpg", parts.netloc, parts.path, urlencode(query), parts.fragment))
    return url


class Settings(BaseSettings):
    model_config = SettingsConfigDict(env_file=ROOT / ".env", env_file_encoding="utf-8", extra="ignore")

    app_env: Literal["development", "production"] = "development"
    database_url: str = f"sqlite+aiosqlite:///{(ROOT / 'data' / 'app.db').as_posix()}"

    # Extraction
    extractor: Literal["claude", "gemini", "mock"] = "claude"
    anthropic_api_key: SecretStr | None = None
    claude_model: str = "claude-opus-5-5"
    extraction_effort: Literal["low", "medium", "high"] = "low"
    gemini_api_key: SecretStr | None = None   # free tier key from aistudio.google.com
    gemini_model: str = "gemini-3.5-flash-lite"
    gemini_fallback_models: str = "gemini-3.5-flash,gemini-3.1-flash-lite"  # tried in order if the primary fails
    gemini_timeout_s: int = 30
    gemini_thinking_level: Literal["LOW", "MEDIUM", "HIGH"] = "LOW"  # LOW keeps extraction ~3 s; accuracy verified on samples

    # Auth / sessions
    session_secret: SecretStr | None = None
    admin_password_hash: SecretStr | None = None  # argon2 hash, see scripts/hash_password.py
    session_max_age_s: int = 8 * 3600

    # Footer contact links (optional; shown only when set)
    contact_name: str | None = None
    contact_email: str | None = None
    contact_phone: str | None = None
    contact_linkedin: str | None = None
    contact_github: str | None = None

    # Upload limits
    max_upload_mb: int = 10
    max_pdf_pages: int = 10

    # Rate limits (slowapi syntax)
    rate_limit_runs: str = "10/minute"
    rate_limit_login: str = "5/minute"
    rate_limit_default: str = "120/minute"
    # Header set by the CDN in front of the app (Render is behind Cloudflare). Empty = don't trust any.
    trusted_client_ip_header: str = "cf-connecting-ip"

    # Business rules
    amount_tolerance_pct: Decimal = Decimal("2.0")   # +/- 2% ...
    amount_tolerance_abs: Decimal = Decimal("500")   # ... or INR 500, whichever is lower
    min_field_confidence: float = 0.80
    near_duplicate_window_days: int = 7
    max_invoice_age_days: int = 180
    po_inference_min_score: float = 0.75

    @model_validator(mode="after")
    def _check(self) -> "Settings":
        self.database_url = normalize_db_url(self.database_url)
        prod = self.app_env == "production"
        missing = []
        if self.extractor == "claude" and not (self.anthropic_api_key and self.anthropic_api_key.get_secret_value()):
            missing.append("ANTHROPIC_API_KEY")
        if self.extractor == "gemini" and not (self.gemini_api_key and self.gemini_api_key.get_secret_value()):
            missing.append("GEMINI_API_KEY")
        if prod:
            if not self.session_secret:
                missing.append("SESSION_SECRET")
            if not self.admin_password_hash:
                missing.append("ADMIN_PASSWORD_HASH")
            if self.database_url.startswith("sqlite"):
                log.warning("Production is running on SQLite; set DATABASE_URL to Postgres for persistence.")
        if missing:
            raise ValueError(f"Missing required environment variables: {', '.join(missing)}")
        if not self.session_secret:
            log.warning("SESSION_SECRET not set: using a random per-process secret (dev only).")
            self.session_secret = SecretStr(secrets.token_urlsafe(48))
        return self

    @property
    def is_prod(self) -> bool:
        return self.app_env == "production"


@lru_cache
def get_settings() -> Settings:
    return Settings()
