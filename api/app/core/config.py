from functools import lru_cache
from pathlib import Path
from typing import Literal
from urllib.parse import parse_qsl, urlencode, urlsplit, urlunsplit

from pydantic import Field
from pydantic_settings import BaseSettings, SettingsConfigDict


def normalize_db_url(url: str) -> str:
    """Accept plain Neon/Supabase URLs (postgres://...?sslmode=require) and make them asyncpg-compatible."""
    if url.startswith("postgres://"):
        url = "postgresql://" + url[len("postgres://") :]
    if url.startswith("postgresql://"):
        url = "postgresql+asyncpg://" + url[len("postgresql://") :]
    if url.startswith("postgresql+asyncpg://"):
        parts = urlsplit(url)
        query = dict(parse_qsl(parts.query))
        sslmode = query.pop("sslmode", None)
        query.pop("channel_binding", None)
        if sslmode and sslmode != "disable":
            query["ssl"] = "require"
        url = urlunsplit(parts._replace(query=urlencode(query)))
    return url


class Settings(BaseSettings):
    model_config = SettingsConfigDict(env_file=".env", env_file_encoding="utf-8", extra="ignore")

    database_url: str = "sqlite+aiosqlite:///./twiggy.db"
    jwt_secret: str = "dev-only-change-me-please-32-bytes-min"
    jwt_ttl_hours: int = 24 * 7
    public_base_url: str = "http://localhost:8000"
    web_base_url: str = "http://localhost:5173"
    # Built React app (web/dist). When set, the API also serves the UI, so one origin hosts everything.
    web_dist: str | None = None
    railway_public_domain: str | None = None
    port: int | None = Field(default=None, ge=1, le=65535)
    cors_origins: str = "*"

    eval_enabled: bool = True
    auto_seed: bool = True

    # Commerce rules
    confirmation_ttl_seconds: int = 300
    high_value_threshold: int = 2000
    max_qty_per_item: int = 20
    enforce_open_hours: bool = False
    sim_speed: float = 10.0  # 10 => one simulated minute passes every 6 real seconds

    # Agent
    gemini_api_key: str | None = None
    google_api_key: str | None = None
    gemini_model: str = "gemini-2.5-flash"
    gemini_fallback_model: str | None = None  # tried when the primary model keeps failing; unset = none
    mcp_url: str | None = None
    price_input_per_m: float = 0.30  # USD per 1M input tokens
    price_output_per_m: float = 2.50  # USD per 1M output tokens
    agent_max_steps: int = 12
    weather_enabled: bool = True
    # Where Genie's conversation state lives. "auto" uses the database (Postgres, or the SQLite file) so
    # chats survive a restart; "memory" keeps them in process memory only.
    checkpointer: Literal["auto", "memory"] = "auto"
    # Resilience: a model call is retried on 429/5xx/timeouts, never waiting past the budget in total.
    llm_max_attempts: int = Field(default=4, ge=1, le=8)
    llm_retry_base_seconds: float = Field(default=1.5, ge=0)
    llm_retry_max_seconds: float = Field(default=8.0, ge=0)
    llm_retry_budget_seconds: float = Field(default=20.0, ge=0)

    @property
    def db_url(self) -> str:
        return normalize_db_url(self.database_url)

    @property
    def llm_api_key(self) -> str | None:
        return self.gemini_api_key or self.google_api_key

    @property
    def resolved_public_base_url(self) -> str:
        if self.railway_public_domain and urlsplit(self.public_base_url).hostname in {
            "localhost",
            "127.0.0.1",
        }:
            return f"https://{self.railway_public_domain}"
        return self.public_base_url.rstrip("/")

    @property
    def web_dist_path(self) -> Path | None:
        if not self.web_dist:
            return None
        path = Path(self.web_dist)
        return path if (path / "index.html").is_file() else None

    @property
    def resolved_web_base_url(self) -> str:
        # A same-origin UI owns invite links, even if WEB_BASE_URL still names an old separate front end.
        if self.web_dist_path:
            return self.resolved_public_base_url
        return self.web_base_url.rstrip("/")

    @property
    def resolved_mcp_url(self) -> str:
        if self.mcp_url:
            return self.mcp_url
        # Genie and FastMCP share the container's HTTP listener, not the public proxy's port.
        if self.port is not None:
            return f"http://127.0.0.1:{self.port}/mcp"
        return f"{self.resolved_public_base_url}/mcp"


@lru_cache
def get_settings() -> Settings:
    return Settings()
