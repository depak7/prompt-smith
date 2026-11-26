"""Against the real stack: ``docker compose -f deploy/docker-compose.yml up -d`` then
``uv run pytest -m integration`` with PROMPTSMITH_FLAGSMITH_ENVIRONMENT_KEY set and a
multivariate ``ps_prompt`` flag (two variants, 50/50) in that environment."""

from __future__ import annotations

import collections
import os
import statistics
import time

import pytest

from promptsmith.core.models import CallContext, PromptVariant
from promptsmith.core.resolver import VariantResolver

pytestmark = pytest.mark.integration

KEY = os.environ.get("PROMPTSMITH_FLAGSMITH_ENVIRONMENT_KEY")
API = os.environ.get("PROMPTSMITH_FLAGSMITH_API_URL", "http://localhost:8000/api/v1/")
FALLBACK = PromptVariant(version="fallback", system_prompt="safe")


@pytest.fixture(scope="module")
def resolver():
    if not KEY:
        pytest.skip("PROMPTSMITH_FLAGSMITH_ENVIRONMENT_KEY not set")
    from promptsmith.adapters.flags.flagsmith import flagsmith_evaluator

    evaluator = flagsmith_evaluator(environment_key=KEY, api_url=API, fallback_flags={"ps_prompt": FALLBACK.to_payload()})
    assert evaluator.ready(), "environment document did not load"
    yield VariantResolver(evaluator, "ps_prompt", FALLBACK)
    evaluator.close()


def test_split_is_sticky_per_call_and_roughly_even(resolver):
    counts: collections.Counter[str] = collections.Counter()
    for i in range(2000):
        ctx = CallContext(call_id=f"call-{i}", agent_id="support")
        first = resolver.resolve(ctx)
        assert first.error is None, first.error
        assert first.reason == "SPLIT", first.reason
        counts[first.variant.version] += 1
        if i % 100 == 0:  # same call -> same variant on every turn
            assert {resolver.resolve(ctx).variant.version for _ in range(10)} == {first.variant.version}
    assert set(counts) == {"v2-concise", "v3-warm"}, counts
    assert 0.4 < counts["v2-concise"] / 2000 < 0.6, counts


def test_local_evaluation_p99_under_1ms(resolver):
    samples = []
    for i in range(5000):
        t = time.perf_counter_ns()
        resolver.resolve(CallContext(call_id=f"bench-{i}", user_id=f"u{i}", agent_id="support", cohort="general"))
        samples.append(time.perf_counter_ns() - t)
    q = statistics.quantiles(samples, n=100)
    p50, p99 = q[49] / 1e6, q[98] / 1e6
    print(f"\nflagsmith local eval: p50={p50:.3f}ms p99={p99:.3f}ms")
    assert p99 < 1.0


def test_unreachable_flagsmith_serves_fallback_instantly():
    from promptsmith.adapters.flags.flagsmith import flagsmith_evaluator

    evaluator = flagsmith_evaluator(
        environment_key="ser.unreachable", api_url="http://127.0.0.1:9/api/v1/",
        fallback_flags={"ps_prompt": FALLBACK.to_payload()}, request_timeout_seconds=1,
    )
    try:
        assert not evaluator.ready()
        resolver = VariantResolver(evaluator, "ps_prompt", FALLBACK)
        t = time.perf_counter_ns()
        res = resolver.resolve(CallContext(call_id="c"))
        elapsed_ms = (time.perf_counter_ns() - t) / 1e6
        assert res.variant == FALLBACK and res.reason == "FALLBACK"
        assert elapsed_ms < 1.0, elapsed_ms  # no hidden network call
    finally:
        evaluator.close()
