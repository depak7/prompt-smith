import statistics
import time

from openfeature.flag_evaluation import FlagResolutionDetails
from openfeature.provider.in_memory_provider import InMemoryFlag, InMemoryProvider

from promptsmith.adapters.flags.openfeature import OpenFeatureEvaluator
from promptsmith.adapters.signals.http_headers import HeaderSignals
from promptsmith.bootstrap import NoFlags
from promptsmith.core.agents import DEFAULT_AGENT, agent_from_flag, flag_key, normalize_agent_id
from promptsmith.core.models import CallContext, PromptVariant
from promptsmith.core.ports import RequestMeta
from promptsmith.core.resolver import INVALID_AGENT, VariantResolver
from tests.conftest import static_evaluator

FALLBACK = PromptVariant(version="fallback", system_prompt="safe")
CTX = CallContext(call_id="c1", user_id="u1", agent_id="support")


def resolve(evaluator, ctx=CTX):
    return VariantResolver(evaluator, FALLBACK).resolve(ctx)


def test_each_agent_gets_its_own_prompts():
    evaluator = static_evaluator({"agent_support": {"version": "s1"}, "agent_billing": {"version": "b1"}})
    assert resolve(evaluator).variant.version == "s1"
    billing = resolve(evaluator, CallContext(call_id="c2", agent_id="Billing"))  # IDs are case-insensitive
    assert (billing.variant.version, billing.flag_key) == ("b1", "agent_billing")


def test_request_without_agent_uses_default_agent():
    res = resolve(static_evaluator({"agent_default": {"version": "d1"}}), CallContext(call_id="c"))
    assert (res.variant.version, res.flag_key) == ("d1", "agent_default")


def test_unknown_agent_falls_back():
    res = resolve(static_evaluator({"agent_support": {"version": "s1"}}), CallContext(agent_id="nobody"))
    assert res.variant == FALLBACK and res.reason == "FALLBACK" and "not found" in res.error


def test_invalid_agent_id_falls_back_without_touching_flags():
    res = resolve(NoFlags(), CallContext(agent_id="../etc/passwd"))
    assert (res.variant, res.flag_key, res.reason) == (FALLBACK, INVALID_AGENT, "FALLBACK")
    assert "invalid agent id" in res.error


def test_agent_id_rules():
    assert normalize_agent_id(None) == normalize_agent_id("  ") == DEFAULT_AGENT
    assert normalize_agent_id(" Front-Desk_2 ") == "front-desk_2"
    for bad in ("-x", "a b", "a/b", "x" * 64, "émile"):
        try:
            normalize_agent_id(bad)
            raise AssertionError(bad)
        except ValueError:
            pass
    assert agent_from_flag(flag_key("billing")) == "billing" and agent_from_flag("ps_prompt") is None


def test_evaluator_exception_falls_back():
    class Exploding(NoFlags):
        def evaluate(self, *a):
            raise RuntimeError("flag service on fire")

    res = resolve(Exploding())
    assert res.variant == FALLBACK and "on fire" in res.error


def test_malformed_payload_falls_back():
    res = resolve(static_evaluator({"agent_support": {"system_prompt": "no version"}}))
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
    resolver = VariantResolver(static_evaluator({"agent_support": {"version": "v2"}}), FALLBACK)
    samples = []
    for i in range(3000):
        t = time.perf_counter_ns()
        resolver.resolve(CallContext(call_id=f"call-{i}", user_id=f"u{i}", agent_id="support"))
        samples.append(time.perf_counter_ns() - t)
    assert statistics.quantiles(samples, n=100)[98] / 1e6 < 1.0


def test_caller_id_drives_the_split():
    # The same caller must land on the same version across calls, so the split
    # is keyed by caller ID; the call ID is only used when the caller is unknown.
    assert CallContext(call_id="c1", user_id="u1").targeting_key == "u1"
    assert CallContext(call_id="c1").targeting_key == "c1"


def test_context_and_label_reach_the_provider():
    seen = {}

    def by_label(flag, ctx):
        seen.update(targeting_key=ctx.targeting_key, **ctx.attributes)
        name = "vip" if ctx.attributes.get("label") == "vip" else "everyone"
        return FlagResolutionDetails(value=flag.variants[name], variant=name, reason="TARGETING_MATCH")

    provider = InMemoryProvider({"f": InMemoryFlag("everyone", {"everyone": {"version": "e"}, "vip": {"version": "v"}}, context_evaluator=by_label)})
    result = OpenFeatureEvaluator(provider, extra_attributes={"transient": True}).evaluate(
        "f", CallContext(call_id="c", user_id="u", label="vip"), {})
    assert result.value == {"version": "v"} and result.reason == "TARGETING_MATCH"
    assert seen["targeting_key"] == "u" and seen["label"] == "vip" and seen["transient"] is True


def test_header_signals():
    meta = RequestMeta({"x-call-id": "c9", "x-user-id": "u9", "x-label": " VIP "}, {"agent_id": "billing"}, {"user": "body-user"})
    ctx = HeaderSignals().extract(meta)
    assert (ctx.call_id, ctx.user_id, ctx.agent_id, ctx.label, ctx.targeting_key) == ("c9", "u9", "billing", "vip", "u9")


def test_header_signals_fallbacks():
    ctx = HeaderSignals().extract(RequestMeta({"x-agent-id": "a"}, {}, {"user": "u"}))
    assert (ctx.agent_id, ctx.user_id, ctx.label, ctx.targeting_key) == ("a", "u", None, "u")
