"""Call pinning + turn capture against real Postgres (docker compose stack, migrated)."""

from __future__ import annotations

import asyncio
import os
import uuid

import asyncpg
import httpx
import pytest

from promptsmith.adapters.llm.openai_compat import OpenAICompatLLM
from promptsmith.adapters.store.postgres import PostgresStore
from promptsmith.app import create_app
from promptsmith.bootstrap import build_container
from promptsmith.config import Settings
from promptsmith.core.models import CallContext, PromptVariant
from tests.conftest import V2, FakeUpstream, static_evaluator

pytestmark = pytest.mark.integration

DSN = os.environ.get("PROMPTSMITH_DATABASE_URL", "postgresql://postgres:postgres@localhost:55432/promptsmith")


@pytest.fixture
async def db():
    conn = await asyncpg.connect(DSN)
    prefix = f"it-{uuid.uuid4().hex[:8]}"
    yield conn, prefix
    await conn.execute("DELETE FROM turns WHERE call_id LIKE $1", prefix + "%")
    await conn.execute("DELETE FROM calls WHERE call_id LIKE $1", prefix + "%")
    await conn.close()


@pytest.fixture
async def store():
    s = PostgresStore(DSN)
    await s.start(idle_timeout_s=120, sweep_every_s=3600)
    yield s
    await s.aclose()


async def test_concurrent_replicas_agree_on_one_pin(db, store):
    conn, prefix = db
    ctx = CallContext(call_id=f"{prefix}-race", agent_id="support", user_id="u1")
    variants = [PromptVariant(f"v{i}", system_prompt=f"prompt {i}") for i in range(10)]
    results = await asyncio.gather(*(store.pin(ctx, "agent_support", v) for v in variants))
    assert len(set(results)) == 1  # every replica got the same variant back
    row = await conn.fetchrow("SELECT agent_id, user_id, variant->>'version' AS v FROM calls WHERE call_id = $1", ctx.call_id)
    assert (row["agent_id"], row["user_id"], row["v"]) == ("support", "u1", results[0].version)


async def test_end_explicit_and_idle(db, store):
    conn, prefix = db
    for name in ("explicit", "idle", "active"):
        await store.pin(CallContext(call_id=f"{prefix}-{name}"), "agent_support", PromptVariant("v1"))
    await conn.execute("UPDATE calls SET last_turn_at = now() - interval '5 minutes' WHERE call_id = $1", f"{prefix}-idle")

    assert await store.end_call(f"{prefix}-explicit") is True
    assert await store.end_call(f"{prefix}-unknown") is False
    assert await store.end_idle_calls(120) >= 1
    rows = {r["call_id"].removeprefix(prefix + "-"): r["end_reason"] for r in
            await conn.fetch("SELECT call_id, end_reason FROM calls WHERE call_id LIKE $1", prefix + "%")}
    assert rows == {"explicit": "explicit", "idle": "idle", "active": None}


async def test_gateway_records_every_turn_and_pins_across_weight_change(db, store):
    conn, prefix = db
    upstream = FakeUpstream()
    flags = {"agent_support": V2}
    container = build_container(
        Settings(_env_file=None, flag_provider="none"),
        evaluator=static_evaluator(flags),
        llm=OpenAICompatLLM("http://up.test/v1", "sk", transport=httpx.MockTransport(upstream)),
        store=store,
    )
    client = httpx.AsyncClient(transport=httpx.ASGITransport(app=create_app(container)), base_url="http://gw.test")
    call = f"{prefix}-call"
    headers = {"X-Call-Id": call, "X-User-Id": "caller-7"}

    def turn(text, stream=False):
        return {"model": "m", "stream": stream, "messages": [{"role": "user", "content": text}]}

    r1 = await client.post("/agents/support/v1/chat/completions", json=turn("hello"), headers=headers)
    # the flag changes mid-call; this call must not notice, a new call must
    container.pipeline.resolver._resolver._evaluator = static_evaluator({"agent_support": {"version": "v9", "system_prompt": "new"}})
    container.pipeline.resolver.forget(call)  # force the DB path, as a different replica would
    r2 = await client.post("/agents/support/v1/chat/completions", json=turn("what are your hours?", stream=True), headers=headers)
    other = await client.post("/agents/support/v1/chat/completions", json=turn("hi"), headers={"X-Call-Id": f"{prefix}-other"})

    assert [r1.headers["x-promptsmith-variant"], r2.headers["x-promptsmith-variant"]] == ["v2-concise", "v2-concise"]
    assert r2.headers["x-promptsmith-flag-reason"] == "PINNED"
    assert other.headers["x-promptsmith-variant"] == "v9"
    assert upstream.last_body()["messages"][0]["content"] == "new"  # the other call got the new prompt text

    end = await client.post(f"/agents/support/v1/calls/{call}/end")
    assert end.json() == {"call_id": call, "ended": True}
    assert (await client.post(f"/v1/calls/{prefix}-nope/end")).status_code == 404

    await store._queue.join()  # wait for the batched writer
    turns = await conn.fetch(
        "SELECT variant_version, flag_reason, stream, status, user_text, response_text, ttft_ms FROM turns WHERE call_id = $1 ORDER BY id", call
    )
    assert [(t["variant_version"], t["flag_reason"], t["stream"], t["user_text"], t["response_text"]) for t in turns] == [
        ("v2-concise", "STATIC", False, "hello", "Hello there."),
        ("v2-concise", "PINNED", True, "what are your hours?", "Hello there."),
    ]
    assert all(t["status"] == 200 and t["ttft_ms"] is not None for t in turns)
    call_row = await conn.fetchrow("SELECT agent_id, user_id, end_reason, variant->>'system_prompt' AS p FROM calls WHERE call_id = $1", call)
    assert dict(call_row) == {"agent_id": "support", "user_id": "caller-7", "end_reason": "explicit",
                              "p": "You are {{agent_id}}. Two sentences max."}


async def test_late_turn_reopens_idle_ended_call(db, store):
    conn, prefix = db
    from promptsmith.core.models import Resolution, TurnRecord

    ctx = CallContext(call_id=f"{prefix}-paused")
    variant = await store.pin(ctx, "agent_support", PromptVariant("v1"))
    await conn.execute("UPDATE calls SET last_turn_at = now() - interval '5 minutes' WHERE call_id = $1", ctx.call_id)
    await store.end_idle_calls(120)
    store.record(TurnRecord(ctx, Resolution(variant, "agent_support", "PINNED", 1), "m", False, 200, user_text="still there?"))
    await store._queue.join()
    row = await conn.fetchrow("SELECT ended_at, end_reason FROM calls WHERE call_id = $1", ctx.call_id)
    assert (row["ended_at"], row["end_reason"]) == (None, None)
