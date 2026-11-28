"""Ports: the only seams between the core and the outside world.

Ports for later checkpoints (judge, experiment sink) are added when the
checkpoint that uses them lands.
"""

from __future__ import annotations

from collections.abc import AsyncIterator, Mapping
from dataclasses import dataclass
from typing import Any, Protocol

from promptsmith.core.models import CallContext, FlagResult, PromptVariant, TurnRecord


class FlagEvaluator(Protocol):
    """Evaluates a JSON flag for a call. Must be in-process (no network on the hot path)."""

    def evaluate(self, flag_key: str, context: CallContext, default: Mapping[str, Any]) -> FlagResult: ...

    def ready(self) -> bool:
        """True once flag data has been loaded at least once."""
        ...

    def refresh(self) -> None:
        """Reload flag data now (blocking) instead of waiting for the next poll."""
        ...

    def close(self) -> None: ...


@dataclass(frozen=True, slots=True)
class UpstreamResponse:
    status: int
    body: Any


@dataclass(frozen=True, slots=True)
class StreamChunk:
    """One SSE line, passed through verbatim, plus what the core needs from it."""

    raw: bytes
    text: str = ""  # assistant content carried by this line
    has_delta: bool = False  # carries content or tool-call tokens (marks TTFT)
    finish_reason: str | None = None
    done: bool = False


class UpstreamStream(Protocol):
    status: int

    def __aiter__(self) -> AsyncIterator[StreamChunk]: ...

    async def read_error(self) -> Any:
        """Body of a non-2xx response."""
        ...

    async def aclose(self) -> None: ...


class UpstreamError(Exception):
    """Transport failure (connect, timeout) before any response."""


class LLMClient(Protocol):
    async def complete(self, body: Mapping[str, Any], authorization: str | None) -> UpstreamResponse: ...

    async def open_stream(self, body: Mapping[str, Any], authorization: str | None) -> UpstreamStream:
        """Send the request and return once response headers arrive."""
        ...

    async def aclose(self) -> None: ...


@dataclass(frozen=True, slots=True)
class RequestMeta:
    """Framework-free view of an inbound request."""

    headers: Mapping[str, str]  # lower-cased keys
    path_params: Mapping[str, str]
    body: Mapping[str, Any]


class CallSignals(Protocol):
    def extract(self, request: RequestMeta) -> CallContext: ...


class TurnRecorder(Protocol):
    def record(self, turn: TurnRecord) -> None:
        """Must not block: hand off and return."""
        ...


class ExperimentSink(Protocol):
    """Reports experiment events to the flag system so it can compare prompt versions:
    an *exposure* when a caller is first served a version, a *conversion* when a call's
    outcome is known. Both use the same identity (the caller ID, else the call ID), which
    is what lets the flag system join them. Must not block and must never raise."""

    def expose(self, flag_key: str, identity: str) -> None: ...

    def convert(
        self, event: str, identity: str, *, value: float | None = None, metadata: Mapping[str, Any] | None = None
    ) -> None: ...

    def close(self) -> None: ...


class CallStore(Protocol):
    """Shared record of calls. Doubles as the pin store: a call's variant is fixed
    by whichever replica records the call first."""

    async def pin(self, context: CallContext, flag_key: str, variant: PromptVariant) -> PromptVariant:
        """Record the call with ``variant`` if it is new; return the variant the call is pinned to."""
        ...

    async def end_call(self, call_id: str) -> bool:
        """Mark a call ended. False if the call is unknown."""
        ...

    async def end_idle_calls(self, idle_seconds: float) -> int:
        """End calls with no turn for ``idle_seconds``. Returns how many were ended."""
        ...


# ------------------------------------------------------------- prompt registry


@dataclass(frozen=True, slots=True)
class VariantState:
    """One variant as the flag system holds it."""

    variant: PromptVariant
    weight: float  # percent of traffic, 0..100


@dataclass(frozen=True, slots=True)
class FlagInfo:
    key: str
    description: str = ""


class RolloutControlPlane(Protocol):
    """Admin side of the flag system (OpenFeature only reads). The flag system is
    the single source of truth for prompt versions and weights."""

    async def get_variants(self, flag_key: str) -> list[VariantState]:
        """All variants of the flag with their weights; empty if the flag doesn't exist."""
        ...

    async def upsert_variant(self, flag_key: str, variant: PromptVariant) -> None:
        """Create or overwrite the variant named ``variant.version``. Creates the flag
        if needed (first variant gets 100%); a new variant starts at 0%."""
        ...

    async def set_weights(self, flag_key: str, weights: Mapping[str, float]) -> None:
        """``weights`` maps every variant version to a percentage; they sum to 100."""
        ...

    async def set_label_override(self, flag_key: str, label: str, variant: PromptVariant | None) -> None:
        """Serve ``variant`` to every caller the bot labels ``label``, ignoring the split.
        ``None`` removes the rule."""
        ...

    async def get_label_overrides(self, flag_key: str) -> dict[str, str]:
        """Label rules on this flag: label -> version."""
        ...

    async def list_flags(self, prefix: str) -> list[FlagInfo]:
        """Flags whose key starts with ``prefix``."""
        ...

    async def set_description(self, flag_key: str, description: str) -> None: ...

    async def aclose(self) -> None: ...

