"""Governor + RolloutStore against real Postgres (control plane faked; the Flagsmith
side of weights and label rules is covered in test_registry_live)."""

from __future__ import annotations

import asyncio
import os
import uuid

import asyncpg
import pytest

from promptsmith.adapters.store.postgres import PostgresStore
from promptsmith.core.governance import Governor
from promptsmith.core.models import CallContext, PromptVariant
from tests.test_governance import LabelControlPlane

pytestmark = pytest.mark.integration
DSN = os.environ.get("PROMPTSMITH_DATABASE_URL", "postgresql://postgres:postgres@localhost:55432/promptsmith")


@pytest.fixture
async def env():
    conn = await asyncpg.connect(DSN)
    store = PostgresStore(DSN)
    await store.start(idle_timeout_s=120, sweep_every_s=3600)
    flag = f"agent_gov-{uuid.uuid4().hex[:8]}"
    await store.put_eval_config(flag, {"rollout": {"steps": [5, 25, 50, 100], "rollback_min_calls": 4,
                                                   "rollback_pass_rate": 0.75, "promote_min_calls": 5,
                                                   "promote_pass_rate": 0.8}})
    cp = LabelControlPlane()
    for version in ("v1", "v2"):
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


def weights(cp, flag):
    return {v: s.weight for v, s in cp.flags[flag].items()}


async def test_growth_requested_once_across_replicas_then_approved(env):
    conn, store, cp, flag = env
    replica_a, replica_b = Governor(store, cp), Governor(store, cp)
    rollout = await replica_a.start_rollout(flag, "v2")
    assert (rollout.percent, rollout.trusted, tuple(rollout.steps)) == (5, "v1", (5, 25, 50, 100))
    assert weights(cp, flag) == {"v1": 95, "v2": 5}

    await evaluated_calls(conn, store, flag, "v2", [True] * 5)
    await evaluated_calls(conn, store, flag, "v1", [False] * 5)  # the trusted version's calls don't count
    await asyncio.gather(replica_a.tick(), replica_b.tick(), replica_a.tick())
    mine = [r for r in await store.list_requests("pending") if r["flag_key"] == flag]
    assert len(mine) == 1 and (mine[0]["from_percent"], mine[0]["to_percent"], mine[0]["calls"]) == (5, 25, 5)

    await replica_b.approve(mine[0]["id"])
    assert weights(cp, flag) == {"v1": 75, "v2": 25}
    # the step clock restarted: the 5 earlier passes are not evidence for the next step
    await replica_a.tick()
    assert not [r for r in await store.list_requests("pending") if r["flag_key"] == flag]

    [listed] = await store.list_rollouts(flag)
    assert (listed["percent"], listed["trusted"]) == (25, "v1")
    assert [e["event"] for e in listed["events"]] == ["started", "ready", "grown"]


async def test_step_back_from_real_evaluations(env):
    conn, store, cp, flag = env
    gov = Governor(store, cp)
    await gov.start_rollout(flag, "v2")
    await evaluated_calls(conn, store, flag, "v2", [True, False, False, False])
    await gov.tick()
    assert (await store.active_rollout(flag)) is None and weights(cp, flag) == {"v1": 100, "v2": 0}
    [listed] = await store.list_rollouts(flag)
    assert listed["status"] == "rolled_back"
    assert listed["events"][-1]["detail"] == {"pass_rate": 0.25, "calls": 4, "bar": 0.75, "callers_back_to": "v1"}


async def test_only_one_active_rollout_per_agent_even_under_race(env):
    conn, store, cp, flag = env
    await cp.upsert_variant(flag, PromptVariant("v3", system_prompt="v3"))
    gov = Governor(store, cp)
    results = await asyncio.gather(gov.start_rollout(flag, "v2"), gov.start_rollout(flag, "v3"), return_exceptions=True)
    assert sum(not isinstance(r, Exception) for r in results) == 1
    assert await conn.fetchval("SELECT count(*) FROM rollouts WHERE flag_key = $1 AND status = 'active'", flag) == 1
