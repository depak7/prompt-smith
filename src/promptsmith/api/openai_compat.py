"""OpenAI-compatible HTTP surface. Clients change only their base_url:

    http://gateway:8080/v1                      (agent identified by X-Agent-Id, or not at all)
    http://gateway:8080/agents/<agent_id>/v1    (agent identified by path)
"""

from __future__ import annotations

import hmac
import time
from typing import TYPE_CHECKING, Any

from fastapi import APIRouter, Request
from fastapi.responses import JSONResponse, Response, StreamingResponse

from promptsmith.core.ports import RequestMeta, UpstreamError, UpstreamResponse

if TYPE_CHECKING:
    from promptsmith.bootstrap import Container

router = APIRouter()


def _error(status: int, message: str, type_: str, headers: dict[str, str] | None = None) -> JSONResponse:
    return JSONResponse({"error": {"message": message, "type": type_}}, status_code=status, headers=headers)


def _authorize(request: Request, container: Container) -> tuple[str | None, JSONResponse | None]:
    """Gateway auth. With api_keys set the caller's token is checked and NOT forwarded;
    otherwise it is passed through to key-less upstreams. Returns (authorization, denial)."""
    authorization = request.headers.get("authorization")
    if not container.settings.api_keys:
        return authorization, None
    token = (authorization or "").removeprefix("Bearer ").strip()
    if not any(hmac.compare_digest(token, k) for k in container.settings.api_keys):
        return None, _error(401, "invalid PromptSmith API key", "authentication_error")
    return None, None


@router.post("/v1/chat/completions")
@router.post("/agents/{agent_id}/v1/chat/completions")
async def chat_completions(request: Request) -> Response:
    started = time.perf_counter_ns()
    container: Container = request.app.state.container
    authorization, denied = _authorize(request, container)
    if denied:
        return denied

    try:
        body: Any = await request.json()
    except ValueError:
        return _error(400, "request body must be JSON", "invalid_request_error")
    if not isinstance(body, dict) or not isinstance(body.get("messages"), list):
        return _error(400, "'messages' must be a list", "invalid_request_error")

    meta = RequestMeta({k.lower(): v for k, v in request.headers.items()}, dict(request.path_params), body)
    turn = await container.pipeline.prepare(body, container.signals.extract(meta), started)
    headers = {
        "X-Promptsmith-Variant": turn.resolution.variant.version,
        "X-Promptsmith-Flag-Reason": turn.resolution.reason,
        "X-Promptsmith-Eval-Us": str(turn.resolution.eval_us),
    }

    try:
        if not turn.stream:
            resp = await container.pipeline.complete(turn, authorization)
            return JSONResponse(resp.body, status_code=resp.status, headers=headers)
        result = await container.pipeline.stream(turn, authorization)
    except UpstreamError as exc:
        return _error(502, str(exc), "upstream_unavailable", headers)

    if isinstance(result, UpstreamResponse):  # upstream rejected the request: relay its error
        return JSONResponse(result.body, status_code=result.status, headers=headers)
    headers.update({"Cache-Control": "no-cache", "X-Accel-Buffering": "no"})
    return StreamingResponse(result, media_type="text/event-stream", headers=headers)


@router.post("/v1/calls/{call_id}/end")
@router.post("/agents/{agent_id}/v1/calls/{call_id}/end")
async def end_call(request: Request, call_id: str) -> Response:
    """Tell PromptSmith the call hung up (otherwise it ends after the idle timeout)."""
    container: Container = request.app.state.container
    _, denied = _authorize(request, container)
    if denied:
        return denied
    if container.store is None:
        return _error(404, "call tracking is not enabled (PROMPTSMITH_DATABASE_URL not set)", "not_found")
    if not await container.store.end_call(call_id):
        return _error(404, f"unknown call {call_id!r}", "not_found")
    container.pipeline.resolver.forget(call_id)
    return JSONResponse({"call_id": call_id, "ended": True})
