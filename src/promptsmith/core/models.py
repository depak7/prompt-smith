"""Plain data types shared by the core and every adapter."""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass
from typing import Any


@dataclass(frozen=True, slots=True)
class CallContext:
    """Who/what a turn belongs to. Built by a ``CallSignals`` adapter."""

    call_id: str | None = None
    user_id: str | None = None
    agent_id: str | None = None
    label: str | None = None  # optional caller label from the bot, e.g. "vip"

    @property
    def targeting_key(self) -> str | None:
        """Identity for the percentage split. The caller first, so a returning caller
        always lands on the same version; the call when the caller is unknown."""
        return self.user_id or self.call_id or self.agent_id

    def attributes(self) -> dict[str, str]:
        """Traits handed to the flag system for label rules."""
        return {
            key: value
            for key in ("call_id", "user_id", "agent_id", "label")
            if (value := getattr(self, key)) is not None
        }


@dataclass(frozen=True, slots=True)
class PromptVariant:
    """One prompt version: the JSON payload stored as a flag variant value::

        {"version": "v2-concise", "system_prompt": "...", "model": "gpt-4o-mini",
         "temperature": 0.3, "max_tokens": 150}

    Without a ``system_prompt`` the caller's own prompt is left untouched.
    """

    version: str
    system_prompt: str | None = None
    model: str | None = None
    temperature: float | None = None
    max_tokens: int | None = None

    @classmethod
    def from_payload(cls, payload: Mapping[str, Any]) -> PromptVariant:
        if not payload.get("version"):
            raise ValueError("variant payload needs a 'version'")
        return cls(
            version=str(payload["version"]),
            system_prompt=payload.get("system_prompt"),
            model=payload.get("model"),
            temperature=payload.get("temperature"),
            max_tokens=payload.get("max_tokens"),
        )

    def to_payload(self) -> dict[str, Any]:
        fields = ("version", "system_prompt", "model", "temperature", "max_tokens")
        return {k: v for k in fields if (v := getattr(self, k)) is not None}


@dataclass(frozen=True, slots=True)
class FlagResult:
    """Raw output of a ``FlagEvaluator``."""

    value: Mapping[str, Any]
    reason: str = "UNKNOWN"
    error: str | None = None  # set when the evaluator fell back to the default


@dataclass(frozen=True, slots=True)
class Resolution:
    """The variant chosen for a turn and why."""

    variant: PromptVariant
    flag_key: str
    reason: str  # SPLIT | TARGETING_MATCH | STATIC | FALLBACK ...
    eval_us: int
    error: str | None = None


@dataclass(slots=True)
class TurnRecord:
    """Everything measured about one LLM turn."""

    context: CallContext
    resolution: Resolution
    model: str | None
    stream: bool
    status: int
    ttft_ms: float | None = None
    total_ms: float | None = None
    user_text: str = ""  # the caller's latest message
    response_text: str = ""
    finish_reason: str | None = None
    error: str | None = None
