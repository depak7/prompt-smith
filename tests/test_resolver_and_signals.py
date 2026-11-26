import statistics
import time

from openfeature.flag_evaluation import FlagResolutionDetails
from openfeature.provider.in_memory_provider import InMemoryFlag, InMemoryProvider

from promptsmith.adapters.flags.openfeature import OpenFeatureEvaluator
from promptsmith.adapters.signals.http_headers import HeaderSignals
from promptsmith.bootstrap import NoFlags
from promptsmith.core.models import CallContext, PromptVariant
from promptsmith.core.ports import RequestMeta
from promptsmith.core.resolver import VariantResolver
from tests.conftest import static_evaluator

FALLBACK = PromptVariant(version="fallback", system_prompt="safe")
CTX = CallContext(call_id="c1", user_id="u1", agent_id="support")


def resolve(evaluator):
    return VariantResolver(evaluator, "ps_prompt", FALLBACK).resolve(CTX)


def test_resolves_variant_from_flag():
    res = resolve(static_evaluator({"ps_prompt": {"version": "v2", "system_prompt": "x"}}))
    assert (res.variant.version, res.reason, res.error) == ("v2", "STATIC", None)


def test_missing_flag_falls_back():
    res = resolve(static_evaluator({}))
    assert res.variant == FALLBACK and res.reason == "FALLBACK" and "not found" in res.error


def test_evaluator_exception_falls_back():
    class Exploding(NoFlags):
        def evaluate(self, *a):
            raise RuntimeError("flag service on fire")

    res = resolve(Exploding())
    assert res.variant == FALLBACK and "on fire" in res.error


def test_malformed_payload_falls_back():
    res = resolve(static_evaluator({"ps_prompt": {"system_prompt": "no version"}}))
    assert res.variant == FALLBACK and "version" in res.error


def test_not_ready_provider_is_never_called():
    class Boom:
        def __getattr__(self, name):
            raise AssertionError(f"provider touched: {name}")

    evaluator = static_evaluator({})
    evaluator._ready_check = lambda: False
    evaluator._client = Boom()
    res = resolve(evaluator)
    assert res.reason == "FALLBACK" and "not ready" in res.error


def test_evaluation_p99_under_1ms():
    resolver = VariantResolver(static_evaluator({"ps_prompt": {"version": "v2"}}), "ps_prompt", FALLBACK)
    samples = []
    for i in range(3000):
        t = time.perf_counter_ns()
        resolver.resolve(CallContext(call_id=f"call-{i}", agent_id="support"))
        samples.append(time.perf_counter_ns() - t)
    assert statistics.quantiles(samples, n=100)[98] / 1e6 < 1.0


def test_context_reaches_the_provider():
    seen = {}

    def by_cohort(flag, ctx):
        seen.update(targeting_key=ctx.targeting_key, **ctx.attributes)
        name = "beta" if ctx.attributes.get("cohort") == "beta_users" else "ga"
        return FlagResolutionDetails(value=flag.variants[name], variant=name, reason="TARGETING_MATCH")

    provider = InMemoryProvider({"f": InMemoryFlag("ga", {"ga": {"version": "ga"}, "beta": {"version": "beta"}}, context_evaluator=by_cohort)})
    result = OpenFeatureEvaluator(provider, extra_attributes={"transient": True}).evaluate("f", CallContext(call_id="c", cohort="beta_users"), {})
    assert result.value == {"version": "beta"} and result.reason == "TARGETING_MATCH"
    assert seen["targeting_key"] == "c" and seen["cohort"] == "beta_users" and seen["transient"] is True


def test_header_signals():
    meta = RequestMeta({"x-call-id": "c9", "x-user-id": "u9", "x-cohort": "beta_users"}, {"agent_id": "billing"}, {"user": "body-user"})
    ctx = HeaderSignals().extract(meta)
    assert (ctx.call_id, ctx.user_id, ctx.agent_id, ctx.cohort, ctx.targeting_key) == ("c9", "u9", "billing", "beta_users", "c9")


def test_header_signals_fallbacks():
    ctx = HeaderSignals().extract(RequestMeta({"x-agent-id": "a"}, {}, {"user": "u"}))
    assert (ctx.agent_id, ctx.user_id, ctx.targeting_key) == ("a", "u", "u")
