"""Evaluation queue + results against real Postgres (docker compose stack, migrated)."""

from __future__ import annotations

import asyncio
import os
import uuid

import asyncpg
import pytest

from promptsmith.adapters.store.postgres import PostgresStore
from promptsmith.core.evaluation import CallEvaluator, EvalConfig, Threshold
from promptsmith.core.models import CallContext, PromptVariant, Resolution, TurnRecord

pytestmark = pytest.mark.integration
DSN = os.environ.get("PROMPTSMITH_DATABASE_URL", "postgresql://postgres:postgres@localhost:55432/promptsmith")


@pytest.fixture
async def env():
    conn = await asyncpg.connect(DSN)
    store = PostgresStore(DSN)
    await store.start(idle_timeout_s=120, sweep_every_s=3600)
    prefix = f"ev-{uuid.uuid4().hex[:8]}"
    flag = f"flag-{prefix}"
    # don't let calls left over from other runs get claimed by these tests
    await conn.execute("UPDATE calls SET evaluated_at = now() WHERE evaluated_at IS NULL AND ended_at IS NOT NULL")
    yield conn, store, prefix, flag
    await conn.execute("DELETE FROM calls WHERE call_id LIKE $1", prefix + "%")
    await conn.execute("DELETE FROM turns WHERE call_id LIKE $1", prefix + "%")
    await conn.execute("DELETE FROM eval_configs WHERE flag_key = $1", flag)
    await store.aclose()
    await conn.close()


async def make_call(conn, store, call_id, flag, ttfts, ended_ago_s=60):
    ctx = CallContext(call_id=call_id)
    variant = await store.pin(ctx, flag, PromptVariant("v1", system_prompt="Be brief."))
    for i, ttft in enumerate(ttfts):
        store.record(TurnRecord(ctx, Resolution(variant, flag, "PINNED", 1), "m", True, 200,
                                ttft_ms=ttft, total_ms=ttft + 100, user_text=f"q{i}", response_text=f"answer {i}"))
    await store._queue.join()
    await conn.execute(
        "UPDATE calls SET ended_at = now() - make_interval(secs => $2), end_reason = 'explicit' WHERE call_id = $1",
        call_id, ended_ago_s,
    )


async def evaluate(store, call_ids, timeout_s=15):
    """Run a worker, then wait until every call is evaluated. Other replicas (e.g. a
    running gateway on the same database) may evaluate some of them first; that's fine."""
    worker = CallEvaluator(store, None)
    while await worker.run_once() is not None:
        pass
    deadline = asyncio.get_running_loop().time() + timeout_s
    while True:
        calls = {c: await store.get_call(c) for c in call_ids}
        if all(c["evaluated_at"] for c in calls.values()):
            return calls
        assert asyncio.get_running_loop().time() < deadline, "calls were not evaluated in time"
        await asyncio.sleep(0.2)


async def test_end_to_end_evaluation_in_postgres(env):
    conn, store, prefix, flag = env
    await store.put_eval_config(flag, {"judge_sample_percent": 100, "criteria": [],
                                       "thresholds": [{"metric": "ttft_p95_ms", "op": ">", "value": 1000}]})
    assert (await store.get_eval_config(flag)).thresholds == (Threshold("ttft_p95_ms", ">", 1000),)
    await make_call(conn, store, f"{prefix}-fast", flag, [200, 300])
    await make_call(conn, store, f"{prefix}-slow", flag, [200, 1800])
    await make_call(conn, store, f"{prefix}-just-ended", flag, [200], ended_ago_s=0)  # inside the grace period

    calls = await evaluate(store, [f"{prefix}-fast", f"{prefix}-slow"])
    assert (calls[f"{prefix}-fast"]["passed"], calls[f"{prefix}-slow"]["passed"]) == (True, False)

    slow = calls[f"{prefix}-slow"]
    assert slow["passed"] is False and slow["failures"] == ["ttft_p95_ms > 1000 (was 1800)"]
    metrics = {m["name"]: m for m in slow["metrics"]}
    assert metrics["ttft_p95_ms"]["value"] == 1800 and metrics["ttft_p95_ms"]["passed"] is False
    assert metrics["turns"]["value"] == 2 and metrics["turns"]["passed"] is None
    assert (await store.get_call(f"{prefix}-just-ended"))["evaluated_at"] is None


async def test_concurrent_workers_never_share_a_call(env):
    conn, store, prefix, flag = env
    for i in range(20):
        await make_call(conn, store, f"{prefix}-{i}", flag, [100])
    claimed = await asyncio.gather(*(store.claim_ended_call(5) for _ in range(30)))
    ids = [c.call_id for c in claimed if c is not None]
    assert len(ids) == len(set(ids))  # no call is ever handed to two workers
    # every call was claimed exactly once: by these workers, or by another replica on the same database
    unclaimed = await conn.fetchval(
        "SELECT count(*) FROM calls WHERE call_id LIKE $1 AND eval_claimed_at IS NULL", prefix + "%")
    assert unclaimed == 0


async def test_reopened_call_is_evaluated_again(env):
    conn, store, prefix, flag = env
    call_id = f"{prefix}-reopen"
    await make_call(conn, store, call_id, flag, [100])
    await conn.execute("UPDATE calls SET end_reason = 'idle' WHERE call_id = $1", call_id)
    await evaluate(store, [call_id])
    variant = PromptVariant("v1", system_prompt="Be brief.")
    store.record(TurnRecord(CallContext(call_id=call_id), Resolution(variant, flag, "PINNED", 1), "m", True, 200, user_text="still there?"))
    await store._queue.join()
    row = await store.get_call(call_id)
    assert (row["ended_at"], row["evaluated_at"]) == (None, None)


async def test_dashboard_aggregates(env):
    conn, store, prefix, flag = env
    await store.put_eval_config(flag, {"thresholds": [{"metric": "ttft_p95_ms", "op": ">", "value": 1000}]})
    await make_call(conn, store, f"{prefix}-a", flag, [200, 400])
    await make_call(conn, store, f"{prefix}-b", flag, [1500])
    await evaluate(store, [f"{prefix}-a", f"{prefix}-b"])
    agg = (await store.variant_metrics(flag, 24))["v1"]
    assert (agg["calls"], agg["evaluated"], agg["pass_rate"]) == (2, 2, 0.5)
    assert type(agg["pass_rate"]) is float and type(agg["metrics"]["ttft_p95_ms"]["pass_rate"]) is float  # not Decimal
    assert agg["metrics"]["ttft_p95_ms"]["avg"] == 950 and agg["metrics"]["ttft_p95_ms"]["pass_rate"] == 0.5
    assert agg["metrics"]["turns"]["pass_rate"] is None
    failed = await store.recent_calls(flag, failed_only=True, limit=10)
    assert [c["call_id"] for c in failed] == [f"{prefix}-b"]
    assert flag in await store.known_flags()
