"""Settings, read from ``PROMPTSMITH_*`` environment variables (or a .env file)."""

from __future__ import annotations

import json
from typing import Any, Literal

from pydantic import field_validator
from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    model_config = SettingsConfigDict(env_prefix="PROMPTSMITH_", env_file=".env", extra="ignore")

    # Upstream LLM: any OpenAI-compatible base URL. Without a key, the caller's
    # Authorization header is forwarded (bring your own key).
    upstream_base_url: str = "https://api.openai.com/v1"
    upstream_api_key: str | None = None

    # Flags. "none" serves fallback_variant on every turn.
    # Each agent's prompt versions live in the flag "agent_<agent_id>".
    flag_provider: Literal["flagsmith", "none"] = "flagsmith"
    # Served whenever the flag system is unreachable, not loaded yet, or the flag is missing.
    # Without a system_prompt the agent's own prompt is used unchanged.
    fallback_variant: dict[str, Any] = {"version": "fallback"}
    flagsmith_api_url: str = "http://localhost:8000/api/v1/"
    flagsmith_environment_key: str | None = None  # server-side key: ser.…

    # Flagsmith Experimentation: report exposures and call outcomes (call_passed / call_failed) so Flagsmith
    # can show which prompt version wins. Needs flag_provider=flagsmith and a server-side key. Events go to the
    # Flagsmith API ending in /api/ (self-hosted, "Flagsmith database" warehouse) or your own ingestion service.
    experiments: bool = False
    flagsmith_events_url: str | None = None  # default: flagsmith_api_url without the trailing /v1/

    # Prompt registry admin API. control_plane=flagsmith enables the /admin routes.
    control_plane: Literal["flagsmith", "none"] = "none"
    admin_api_key: str | None = None  # Bearer token for /admin routes
    flagsmith_admin_api_key: str | None = None  # organisation Admin API key
    flagsmith_project_id: int | None = None
    flagsmith_environment_client_key: str | None = None  # the environment's client-side key

    # Call tracking + pinning. Without a database every turn is resolved fresh and only logged.
    database_url: str | None = None  # postgresql://user:pass@host:5432/promptsmith
    call_idle_timeout_s: float = 120  # a call with no turn for this long is treated as ended

    # Evaluation of ended calls (needs database_url). Judge criteria per flag need a judge model;
    # the judge uses the upstream base URL / key unless given its own.
    judge_model: str | None = None
    judge_base_url: str | None = None
    judge_api_key: str | None = None
    eval_workers: int = 4

    # Rollout governance (needs database_url and control_plane): how often to check
    # active rollouts for rollback / promotion.
    governor_tick_s: float = 15

    # If set, callers must send one of these as Bearer token; it is never forwarded upstream.
    api_keys: list[str] = []

    log_level: str = "INFO"
    host: str = "0.0.0.0"
    port: int = 8080

    @field_validator("fallback_variant", mode="before")
    @classmethod
    def _json(cls, v: Any) -> Any:
        return json.loads(v) if isinstance(v, str) else v
