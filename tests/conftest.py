from __future__ import annotations

import json
from collections.abc import Callable, Mapping
from typing import Any

import httpx
import pytest
from openfeature.provider.in_memory_provider import InMemoryFlag, InMemoryProvider

from promptsmith.adapters.flags.openfeature import OpenFeatureEvaluator
from promptsmith.adapters.llm.openai_compat import OpenAICompatLLM
from promptsmith.app import create_app
from promptsmith.bootstrap import build_container
from promptsmith.config import Settings
from promptsmith.core.models import TurnRecord

V2 = {
    "version": "v2-concise",
    "system_prompt": "You are {{agent_id}}. Two sentences max.",
    "model": "small-model",
    "temperature": 0.2,
    "max_tokens": 80,
}


def static_evaluator(flags: Mapping[str, Mapping[str, Any]]) -> OpenFeatureEvaluator:
    """Vendor-free OpenFeature evaluator from a {flag_key: payload} map."""
    return OpenFeatureEvaluator(InMemoryProvider(
        {key: InMemoryFlag("static", {"static": dict(payload)}) for key, payload in flags.items()}
    ))


class MemoryRecorder:
    def __init__(self) -> None:
        self.turns: list[TurnRecord] = []

    def record(self, turn: TurnRecord) -> None:
        self.turns.append(turn)


def sse(*deltas: str, finish: str = "stop") -> bytes:
    lines = ["data: " + json.dumps({"choices": [{"index": 0, "delta": {"content": d}, "finish_reason": None}]}) for d in deltas]
    lines.append("data: " + json.dumps({"choices": [{"index": 0, "delta": {}, "finish_reason": finish}]}))
    lines.append("data: [DONE]")
    return ("\n\n".join(lines) + "\n\n").encode()


class FakeUpstream:
    """httpx MockTransport handler that records requests and replays scripted responses."""

    def __init__(self) -> None:
        self.requests: list[httpx.Request] = []
        self.handler: Callable[[httpx.Request], httpx.Response] = self.default

    @staticmethod
    def default(request: httpx.Request) -> httpx.Response:
        if json.loads(request.content).get("stream"):
            return httpx.Response(200, content=sse("Hello", " there."))
        return httpx.Response(200, json={"choices": [
            {"index": 0, "message": {"role": "assistant", "content": "Hello there."}, "finish_reason": "stop"}]})

    def __call__(self, request: httpx.Request) -> httpx.Response:
        self.requests.append(request)
        return self.handler(request)

    def last_body(self) -> dict[str, Any]:
        return json.loads(self.requests[-1].content)


@pytest.fixture
def upstream() -> FakeUpstream:
    return FakeUpstream()


@pytest.fixture
def recorder() -> MemoryRecorder:
    return MemoryRecorder()


@pytest.fixture
def make_client(upstream: FakeUpstream, recorder: MemoryRecorder):
    def factory(flags: dict | None = None, evaluator=None, upstream_key: str | None = "sk-up", **settings: Any):
        cfg = Settings(_env_file=None, flag_provider="none", **settings)
        container = build_container(
            cfg,
            evaluator=evaluator or static_evaluator(flags if flags is not None else {"agent_default": V2, "agent_support-bot": V2}),
            llm=OpenAICompatLLM("http://up.test/v1", upstream_key, transport=httpx.MockTransport(upstream)),
            recorder=recorder,
        )
        return httpx.AsyncClient(transport=httpx.ASGITransport(app=create_app(container)), base_url="http://gw.test")

    return factory


def chat(stream: bool = False) -> dict[str, Any]:
    return {
        "model": "client-model",
        "stream": stream,
        "messages": [{"role": "system", "content": "original system prompt"}, {"role": "user", "content": "hi"}],
    }
