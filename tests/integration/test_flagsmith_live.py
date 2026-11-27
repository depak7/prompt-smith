"""Against the real stack: ``docker compose -f deploy/docker-compose.yml up -d`` then
``uv run pytest -m integration`` with the Flagsmith keys in the environment
(PROMPTSMITH_FLAGSMITH_ENVIRONMENT_KEY, FLAGSMITH_ADMIN_API_KEY, FLAGSMITH_CLIENT_KEY)."""

from __future__ import annotations

import asyncio
import collections
import os
import statistics
import time
import uuid

import pytest

from promptsmith.core.models import CallContext, PromptVariant
from promptsmith.core.resolver import VariantResolver

pytestmark = pytest.mark.integration

KEY = os.environ.get("PROMPTSMITH_FLAGSMITH_ENVIRONMENT_KEY")
API = "http://localhost:8000/api/v1/"
FALLBACK = PromptVariant(version="fallback", system_prompt="safe")


@pytest.fixture(scope="module")
def agent():
    """A throwaway agent with two prompt versions split 50/50 of callers."""
    if not (KEY and os.environ.get("FLAGSMITH_ADMIN_API_KEY")):
        pytest.skip("Flagsmith keys not set")
    from promptsmith.adapters.control_plane.flagsmith import FlagsmithControlPlane
    from promptsmith.core.registry import PromptRegistry

    agent_id = f"it-{uuid.uuid4().hex[:8]}"
    flag = f"agent_{agent_id}"

    def control_plane():  # one per event loop: setup and teardown run in separate loops
        return FlagsmithControlPlane(api_url=API, admin_api_key=os.environ["FLAGSMITH_ADMIN_API_KEY"], project_id=1,
                                     environment_key=os.environ["FLAGSMITH_CLIENT_KEY"])

    async def setup():
        cp = control_plane()
        reg = PromptRegistry(cp)
        await reg.save_version(flag, PromptVariant("v1", system_prompt="one"))
        await reg.save_version(flag, PromptVariant("v2", system_prompt="two"))
        await reg.set_weights(flag, {"v1": 50, "v2": 50})
        await cp.aclose()

    asyncio.run(setup())
    yield agent_id

    async def teardown():
        cp = control_plane()
        if feature := await cp._feature(flag):
            await cp._call("DELETE", f"/projects/1/features/{feature['id']}/")
        await cp.aclose()

    asyncio.run(teardown())


@pytest.fixture(scope="module")
def resolver(agent):
    from promptsmith.adapters.flags.flagsmith import flagsmith_evaluator

    evaluator = flagsmith_evaluator(environment_key=KEY, api_url=API, fallback_for=lambda name: None)
    assert evaluator.ready(), "environment document did not load"
    yield VariantResolver(evaluator, FALLBACK)
    evaluator.close()


def test_split_follows_the_caller_not_the_call(agent, resolver):
    counts: collections.Counter[str] = collections.Counter()
    for i in range(2000):
        res = resolver.resolve(CallContext(call_id=f"call-{i}", user_id=f"caller-{i}", agent_id=agent))
        # Flagsmith reports the trusted (control) version as STATIC, the others as SPLIT
        assert res.error is None and res.reason in ("SPLIT", "STATIC"), res
        counts[res.variant.version] += 1
    assert set(counts) == {"v1", "v2"} and 0.4 < counts["v1"] / 2000 < 0.6, counts
    # a returning caller hears the same version on every new call
    for caller in ("caller-1", "caller-2", "caller-3"):
        heard = {resolver.resolve(CallContext(call_id=f"{caller}-call-{n}", user_id=caller, agent_id=agent)).variant.version
                 for n in range(15)}
        assert len(heard) == 1, (caller, heard)


def test_unknown_agent_falls_back(resolver):
    res = resolver.resolve(CallContext(call_id="c", agent_id="no-such-agent"))
    assert res.variant == FALLBACK and res.reason == "FALLBACK"


def test_local_evaluation_p99_under_1ms(agent, resolver):
    samples = []
    for i in range(5000):
        t = time.perf_counter_ns()
        resolver.resolve(CallContext(call_id=f"bench-{i}", user_id=f"u{i}", agent_id=agent, label="vip"))
        samples.append(time.perf_counter_ns() - t)
    q = statistics.quantiles(samples, n=100)
    print(f"\nflagsmith local eval: p50={q[49] / 1e6:.3f}ms p99={q[98] / 1e6:.3f}ms")
    assert q[98] / 1e6 < 1.0


def test_unreachable_flagsmith_serves_fallback_instantly():
    from promptsmith.adapters.flags.flagsmith import flagsmith_evaluator

    evaluator = flagsmith_evaluator(environment_key="ser.unreachable", api_url="http://127.0.0.1:9/api/v1/",
                                    fallback_for=lambda name: FALLBACK.to_payload(), request_timeout_seconds=1)
    try:
        assert not evaluator.ready()
        t = time.perf_counter_ns()
        res = VariantResolver(evaluator, FALLBACK).resolve(CallContext(call_id="c", agent_id="billing"))
        assert res.variant == FALLBACK and res.reason == "FALLBACK"
        assert (time.perf_counter_ns() - t) / 1e6 < 1.0  # no hidden network call
    finally:
        evaluator.close()
