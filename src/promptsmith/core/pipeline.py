"""Turn pipeline: resolve variant -> rewrite request -> call upstream -> measure -> record."""

from __future__ import annotations

import logging
import time
from collections.abc import AsyncIterator, Mapping
from dataclasses import dataclass
from typing import Any

from promptsmith.core.models import CallContext, Resolution, TurnRecord
from promptsmith.core.ports import LLMClient, TurnRecorder, UpstreamResponse
from promptsmith.core.pinning import PinningResolver
from promptsmith.core.prompts import apply_prompt

log = logging.getLogger(__name__)


@dataclass(slots=True)
class PreparedTurn:
    context: CallContext
    resolution: Resolution
    body: dict[str, Any]
    started_ns: int  # when the gateway received the request

    @property
    def stream(self) -> bool:
        return bool(self.body.get("stream"))


def _last_user_text(messages: list[Any]) -> str:
    for message in reversed(messages):
        if isinstance(message, dict) and message.get("role") == "user":
            content = message.get("content")
            if isinstance(content, list):  # content parts
                return " ".join(p.get("text", "") for p in content if isinstance(p, dict))
            return content if isinstance(content, str) else ""
    return ""


def _ms_since(start_ns: int) -> float:
    return round((time.perf_counter_ns() - start_ns) / 1e6, 2)


class ChatPipeline:
    def __init__(self, resolver: PinningResolver, llm: LLMClient, recorder: TurnRecorder):
        self.resolver = resolver
        self.llm = llm
        self.recorder = recorder

    async def prepare(self, body: Mapping[str, Any], context: CallContext, started_ns: int) -> PreparedTurn:
        resolution = await self.resolver.resolve(context)
        variant = resolution.variant
        out = dict(body)
        out["messages"] = apply_prompt(list(body["messages"]), variant, context.attributes())
        # Flag-controlled settings win over whatever the agent code sent.
        for key in ("model", "temperature", "max_tokens"):
            if (value := getattr(variant, key)) is not None:
                out[key] = value
        return PreparedTurn(context, resolution, out, started_ns)

    def _record(self, turn: PreparedTurn, status: int, **fields: Any) -> None:
        record = TurnRecord(
            turn.context, turn.resolution, turn.body.get("model"), turn.stream, status,
            user_text=_last_user_text(turn.body["messages"]), **fields,
        )
        try:
            self.recorder.record(record)
        except Exception:  # recording must never break a live call
            log.exception("turn recorder failed")

    async def complete(self, turn: PreparedTurn, authorization: str | None) -> UpstreamResponse:
        try:
            resp = await self.llm.complete(turn.body, authorization)
        except Exception as exc:
            self._record(turn, 502, total_ms=_ms_since(turn.started_ns), error=str(exc))
            raise
        total = _ms_since(turn.started_ns)
        if resp.status >= 400:
            self._record(turn, resp.status, total_ms=total, error=str(resp.body)[:500])
            return resp
        choice = (resp.body.get("choices") or [{}])[0]
        # Non-streaming: the first token arrives with the whole response.
        self._record(
            turn, resp.status, ttft_ms=total, total_ms=total,
            response_text=(choice.get("message") or {}).get("content") or "",
            finish_reason=choice.get("finish_reason"),
        )
        return resp

    async def stream(self, turn: PreparedTurn, authorization: str | None) -> AsyncIterator[bytes] | UpstreamResponse:
        """Open the upstream stream. Returns the error response if upstream rejected it,
        otherwise an iterator relaying the SSE bytes verbatim."""
        try:
            upstream = await self.llm.open_stream(turn.body, authorization)
        except Exception as exc:
            self._record(turn, 502, total_ms=_ms_since(turn.started_ns), error=str(exc))
            raise
        if upstream.status >= 400:
            err = await upstream.read_error()
            await upstream.aclose()
            self._record(turn, upstream.status, total_ms=_ms_since(turn.started_ns), error=str(err)[:500])
            return UpstreamResponse(upstream.status, err)
        return self._relay(turn, upstream)

    async def _relay(self, turn: PreparedTurn, upstream: Any) -> AsyncIterator[bytes]:
        ttft: float | None = None
        parts: list[str] = []
        finish: str | None = None
        completed = False
        try:
            async for chunk in upstream:
                if ttft is None and chunk.has_delta:
                    ttft = _ms_since(turn.started_ns)
                parts.append(chunk.text)
                finish = chunk.finish_reason or finish
                completed = completed or chunk.done or chunk.finish_reason is not None
                yield chunk.raw
        finally:
            await upstream.aclose()
            self._record(
                turn, upstream.status, ttft_ms=ttft, total_ms=_ms_since(turn.started_ns),
                response_text="".join(parts), finish_reason=finish,
                error=None if completed else "stream ended early (client disconnect or upstream error)",
            )
