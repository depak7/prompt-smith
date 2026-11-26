"""Governor + RolloutStore against real Postgres (control plane faked; the Flagsmith
side of cohort overrides is covered in test_registry_live)."""

from __future__ import annotations

import asyncio
import os
import uuid

import asyncpg
import pytest

from promptsmith.adapters.store.postgres import PostgresStore
from promptsmith.core.governance import Governor
from promptsmith.core.models import CallContext, PromptVariant
from tests.test_governance import CohortControlPlane

pytestmark = pytest.mark.integration
DSN = os.environ.get("PROMPTSMITH_DATABASE_URL", "postgresql://postgres:postgres@localhost:55432/promptsmith")


@pytest.fixture
async def env():
    conn = await asyncpg.connect(DSN)
    store = PostgresStore(DSN)
    await store.start(idle_timeout_s=120, sweep_every_s=3600)
    flag = f"gov-{uuid.uuid4().hex[:8]}"
    await store.put_eval_config(flag, {"rollout": {"stages": ["internal", "beta_users"], "rollback_min_calls": 4,
                                                   "rollback_pass_rate": 0.75, "promote_min_calls": 5,
                                                   "promote_pass_rate": 0.8}})
    cp = CohortControlPlane()
    for version in ("base", "cand"):
        await cp.upsert_variant(flag, PromptVariant(version, system_prompt=version))
    yield conn, store, cp, flag
    ids = [r["id"] for r in await conn.fetch("SELECT id FROM rollouts WHERE flag_key = $1", flag)]
    await conn.execute("DELETE FROM rollout_events WHERE rollout_id = ANY($1)", ids)
    await conn.execute("DELETE FROM promotion_requests WHERE rollout_id = ANY($1)", ids)
    await conn.execute("DELETE FROM rollouts WHERE flag_key = $1", flag)
    await conn.execute("DELETE FROM calls WHERE flag_key = $1", flag)
    await conn.execute("DELETE FROM eval_configs WHERE flag_key = $1", flag)
    await store.aclose()
    await conn.close()


async def evaluated_calls(conn, store, flag, version, results):
    for passed in results:
        call_id = f"{flag}-{uuid.uuid4().hex[:8]}"
        await store.pin(CallContext(call_id=call_id), flag, PromptVariant(version, system_prompt=version))
        await conn.execute("UPDATE calls SET ended_at = now(), evaluated_at = now(), passed = $2 WHERE call_id = $1",
                           call_id, passed)


async def test_promotion_requested_once_across_replicas_then_approved(env):
    conn, store, cp, flag = env
    replica_a, replica_b = Governor(store, cp), Governor(store, cp)
    rollout = await replica_a.start_rollout(flag, "cand")
    assert (rollout.stage, rollout.baseline, rollout.stages) == ("internal", "base", ("internal", "beta_users"))

    await evaluated_calls(conn, store, flag, "cand", [True] * 5)
    await evaluated_calls(conn, store, flag, "base", [False] * 5)  # other variants don't count
    await asyncio.gather(replica_a.tick(), replica_b.tick(), replica_a.tick())
    pending = await store.list_requests("pending")
    mine = [r for r in pending if r["flag_key"] == flag]
    assert len(mine) == 1 and (mine[0]["to_stage"], mine[0]["calls"], mine[0]["pass_rate"]) == ("beta_users", 5, 1.0)

    await replica_b.approve(mine[0]["id"])
    assert cp.overrides == {(flag, "internal"): "cand", (flag, "beta_users"): "cand"}
    # the stage clock restarted: the 5 old passes are not evidence for the next promotion
    await replica_a.tick()
    assert not [r for r in await store.list_requests("pending") if r["flag_key"] == flag]

    [listed] = await store.list_rollouts(flag)
    assert listed["stage"] == "beta_users"
    assert [e["event"] for e in listed["events"]] == ["started", "promotion_requested", "promoted"]


async def test_rollback_from_real_evaluations(env):
    conn, store, cp, flag = env
    gov = Governor(store, cp)
    await gov.start_rollout(flag, "cand")
    await evaluated_calls(conn, store, flag, "cand", [True, False, False, False])
    await gov.tick()
    assert (await store.active_rollout(flag)) is None
    [listed] = await store.list_rollouts(flag)
    assert listed["status"] == "rolled_back" and cp.overrides == {}
    assert listed["events"][-1]["detail"] == {"pass_rate": 0.25, "calls": 4, "threshold": 0.75, "traffic_to": "base"}


async def test_only_one_active_rollout_per_flag_even_under_race(env):
    conn, store, cp, flag = env
    await cp.upsert_variant(flag, PromptVariant("cand2", system_prompt="c2"))
    gov = Governor(store, cp)
    results = await asyncio.gather(gov.start_rollout(flag, "cand"), gov.start_rollout(flag, "cand2"), return_exceptions=True)
    assert sum(not isinstance(r, Exception) for r in results) == 1
    assert await conn.fetchval("SELECT count(*) FROM rollouts WHERE flag_key = $1 AND status = 'active'", flag) == 1
