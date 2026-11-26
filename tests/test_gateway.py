import json

import httpx

from promptsmith.bootstrap import NoFlags
from tests.conftest import chat, sse


async def test_non_stream_applies_variant(make_client, upstream, recorder):
    r = await make_client().post("/agents/support-bot/v1/chat/completions", json=chat(), headers={"X-Call-Id": "call-1"})
    assert r.status_code == 200 and r.json()["choices"][0]["message"]["content"] == "Hello there."
    assert (r.headers["x-promptsmith-variant"], r.headers["x-promptsmith-flag-reason"]) == ("v2-concise", "STATIC")

    sent = upstream.last_body()
    assert sent["messages"] == [
        {"role": "system", "content": "You are support-bot. Two sentences max."},
        {"role": "user", "content": "hi"},
    ]
    assert (sent["model"], sent["temperature"], sent["max_tokens"]) == ("small-model", 0.2, 80)
    assert upstream.requests[-1].headers["authorization"] == "Bearer sk-up"

    turn = recorder.turns[-1]
    assert (turn.context.call_id, turn.context.agent_id, turn.response_text) == ("call-1", "support-bot", "Hello there.")


async def test_stream_is_relayed_verbatim_and_ttft_recorded(make_client, recorder):
    async with make_client().stream("POST", "/v1/chat/completions", json=chat(stream=True)) as r:
        assert r.status_code == 200 and r.headers["content-type"].startswith("text/event-stream")
        assert r.headers["x-promptsmith-variant"] == "v2-concise"
        body = b"".join([chunk async for chunk in r.aiter_bytes()])
    assert body == sse("Hello", " there.")
    turn = recorder.turns[-1]
    assert (turn.response_text, turn.finish_reason, turn.error) == ("Hello there.", "stop", None)
    assert turn.ttft_ms is not None and turn.ttft_ms <= turn.total_ms


async def test_tool_call_deltas_count_as_first_token(make_client, upstream, recorder):
    tool = {"choices": [{"index": 0, "delta": {"tool_calls": [{"index": 0, "function": {"name": "lookup"}}]}, "finish_reason": None}]}
    done = {"choices": [{"index": 0, "delta": {}, "finish_reason": "tool_calls"}]}
    upstream.handler = lambda req: httpx.Response(200, content=f"data: {json.dumps(tool)}\n\ndata: {json.dumps(done)}\n\ndata: [DONE]\n\n".encode())
    async with make_client().stream("POST", "/v1/chat/completions", json=chat(stream=True)) as r:
        assert b"lookup" in b"".join([c async for c in r.aiter_bytes()])
    assert recorder.turns[-1].ttft_ms is not None and recorder.turns[-1].finish_reason == "tool_calls"


async def test_upstream_errors_are_relayed_for_both_modes(make_client, upstream, recorder):
    err = {"error": {"message": "rate limited", "type": "rate_limit"}}
    upstream.handler = lambda req: httpx.Response(429, json=err)
    client = make_client()
    for stream in (False, True):
        r = await client.post("/v1/chat/completions", json=chat(stream=stream))
        assert (r.status_code, r.json()) == (429, err)
        assert recorder.turns[-1].status == 429 and "rate limited" in recorder.turns[-1].error


async def test_upstream_unreachable_returns_502(make_client, upstream, recorder):
    def down(req):
        raise httpx.ConnectError("refused")

    upstream.handler = down
    r = await make_client().post("/v1/chat/completions", json=chat(stream=True))
    assert r.status_code == 502 and r.json()["error"]["type"] == "upstream_unavailable"
    assert recorder.turns[-1].status == 502


async def test_flag_outage_serves_fallback(make_client, upstream):
    client = make_client(evaluator=NoFlags(), fallback_variant={"version": "safe", "system_prompt": "Be safe."})
    r = await client.post("/v1/chat/completions", json=chat())
    assert r.status_code == 200
    assert (r.headers["x-promptsmith-variant"], r.headers["x-promptsmith-flag-reason"]) == ("safe", "FALLBACK")
    assert upstream.last_body()["messages"][0]["content"] == "Be safe."
    assert (await client.get("/readyz")).json() == {"status": "ok", "flags": "fallback"}


async def test_default_fallback_keeps_agent_prompt(make_client, upstream):
    await make_client(evaluator=NoFlags()).post("/v1/chat/completions", json=chat())
    assert upstream.last_body()["messages"][0]["content"] == "original system prompt"


async def test_byok_passthrough_when_upstream_has_no_key(make_client, upstream):
    await make_client(upstream_key=None).post("/v1/chat/completions", json=chat(), headers={"Authorization": "Bearer sk-client"})
    assert upstream.requests[-1].headers["authorization"] == "Bearer sk-client"


async def test_gateway_api_keys_are_enforced_and_not_forwarded(make_client, upstream):
    client = make_client(upstream_key=None, api_keys=["ps-secret"])
    assert (await client.post("/v1/chat/completions", json=chat())).status_code == 401
    r = await client.post("/v1/chat/completions", json=chat(), headers={"Authorization": "Bearer ps-secret"})
    assert r.status_code == 200 and "authorization" not in upstream.requests[-1].headers


async def test_bad_requests(make_client):
    client = make_client()
    assert (await client.post("/v1/chat/completions", content=b"not json")).status_code == 400
    assert (await client.post("/v1/chat/completions", json={"messages": "x"})).status_code == 400
