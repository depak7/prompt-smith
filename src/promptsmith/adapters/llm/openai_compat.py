"""LLMClient for any OpenAI-compatible HTTP API (OpenAI, Groq, Together, vLLM, Ollama, LiteLLM...)."""

from __future__ import annotations

import json
from collections.abc import AsyncIterator, Mapping
from typing import Any

import httpx

from promptsmith.core.ports import StreamChunk, UpstreamError, UpstreamResponse


def parse_sse_line(line: str) -> StreamChunk:
    raw = (line + "\n").encode()
    if not line.startswith("data:"):
        return StreamChunk(raw=raw)
    data = line[5:].strip()
    if data == "[DONE]":
        return StreamChunk(raw=raw, done=True)
    try:
        payload = json.loads(data)
    except ValueError:
        return StreamChunk(raw=raw)
    text, finish, has_delta = "", None, False
    for choice in payload.get("choices") or ():
        delta = choice.get("delta") or {}
        text += delta.get("content") or ""
        has_delta = has_delta or bool(delta.get("content") or delta.get("tool_calls"))
        finish = choice.get("finish_reason") or finish
    return StreamChunk(raw=raw, text=text, has_delta=has_delta, finish_reason=finish)


class _HttpxStream:
    def __init__(self, response: httpx.Response):
        self._response = response
        self.status = response.status_code

    async def __aiter__(self) -> AsyncIterator[StreamChunk]:
        async for line in self._response.aiter_lines():
            yield parse_sse_line(line)

    async def read_error(self) -> Any:
        await self._response.aread()
        return _json_or_error(self._response)

    async def aclose(self) -> None:
        await self._response.aclose()


def _json_or_error(response: httpx.Response) -> Any:
    try:
        return response.json()
    except ValueError:
        return {"error": {"message": response.text, "type": "upstream_error"}}


class OpenAICompatLLM:
    def __init__(self, base_url: str, api_key: str | None = None, transport: httpx.AsyncBaseTransport | None = None):
        """Without an ``api_key`` the caller's Authorization header is forwarded (bring your own key)."""
        self._url = base_url.rstrip("/") + "/chat/completions"
        self._api_key = api_key
        self._client = httpx.AsyncClient(
            # Fail fast on connect; LLM generations may legitimately take a while.
            timeout=httpx.Timeout(30.0, connect=2.0),
            limits=httpx.Limits(max_connections=500, max_keepalive_connections=100),
            transport=transport,
        )

    def _request(self, body: Mapping[str, Any], authorization: str | None) -> httpx.Request:
        auth = f"Bearer {self._api_key}" if self._api_key else authorization
        headers = {"Authorization": auth} if auth else {}
        return self._client.build_request("POST", self._url, json=dict(body), headers=headers)

    async def _send(self, request: httpx.Request, stream: bool) -> httpx.Response:
        try:
            return await self._client.send(request, stream=stream)
        except httpx.HTTPError as exc:
            raise UpstreamError(f"upstream unreachable: {type(exc).__name__}: {exc}") from exc

    async def complete(self, body: Mapping[str, Any], authorization: str | None) -> UpstreamResponse:
        response = await self._send(self._request(body, authorization), stream=False)
        return UpstreamResponse(response.status_code, _json_or_error(response))

    async def open_stream(self, body: Mapping[str, Any], authorization: str | None) -> _HttpxStream:
        return _HttpxStream(await self._send(self._request(body, authorization), stream=True))

    async def aclose(self) -> None:
        await self._client.aclose()
