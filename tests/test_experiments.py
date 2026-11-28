"""Experiment events: an exposure when a call is first served a version, a conversion when its outcome is known."""

import pytest

from promptsmith.bootstrap import build_experiments
from promptsmith.config import Settings
from promptsmith.core.evaluation import CallEvaluator, EndedCall, EvalConfig, Threshold, TurnData
from promptsmith.core.experiments import CALL_FAILED, CALL_PASSED, NoExperiments
from promptsmith.core.models import CallContext, PromptVariant
from promptsmith.core.pinning import PinningResolver
from promptsmith.core.resolver import VariantResolver
from tests.conftest import static_evaluator
from tests.test_evaluation import T0, turn
from tests.test_pinning import FALLBACK, MemoryCalls


class RecordingSink:
    def __init__(self):
        self.exposures, self.conversions = [], []

    def expose(self, flag_key, identity):
        self.exposures.append((flag_key, identity))

    def convert(self, event, identity, *, value=None, metadata=None):
        self.conversions.append((event, identity, dict(metadata or {})))

    def close(self):
        pass


def resolver():
    return VariantResolver(static_evaluator({"agent_demo": {"version": "v1", "system_prompt": "x"}}), FALLBACK)


async def test_exposure_is_recorded_once_when_the_call_is_first_served():
    sink, store = RecordingSink(), MemoryCalls()
    pinning = PinningResolver(resolver(), store, experiments=sink)
    ctx = CallContext(call_id="c1", agent_id="demo")

    for _ in range(3):  # later turns are PINNED and must not re-record
        await pinning.resolve(ctx)

    assert sink.exposures == [("agent_demo", "c1")]


async def test_exposure_uses_the_caller_when_known_so_a_returning_caller_is_one_identity():
    sink = RecordingSink()
    pinning = PinningResolver(resolver(), MemoryCalls(), experiments=sink)

    await pinning.resolve(CallContext(call_id="c1", user_id="caller-7", agent_id="demo"))

    assert sink.exposures == [("agent_demo", "caller-7")]


async def test_no_exposure_when_the_call_could_not_be_pinned():
    class Down:
        async def pin(self, *a):
            raise ConnectionError("db down")

    sink = RecordingSink()
    await PinningResolver(resolver(), Down(), experiments=sink).resolve(CallContext(call_id="c1", agent_id="demo"))

    assert sink.exposures == []  # the call still got a prompt, but we only count calls we can attribute


async def test_experiments_default_to_a_no_op():
    await PinningResolver(resolver(), MemoryCalls()).resolve(CallContext(call_id="c1", agent_id="demo"))
    NoExperiments().expose("f", "i")
    NoExperiments().convert("e", "i")


async def test_conversion_is_sent_per_ended_call_under_the_same_identity():
    class Store:
        def __init__(self):
            self.queue = [
                EndedCall("a", "agent_demo", PromptVariant("v1"), [turn()], user_id="caller-7"),
                EndedCall("b", "agent_demo", PromptVariant("v2"), [turn(ttft=5000)]),  # anonymous caller: the call ID
            ]

        async def claim_ended_call(self, grace_s):
            return self.queue.pop(0) if self.queue else None

        async def get_eval_config(self, flag_key):
            return EvalConfig(thresholds=[Threshold("ttft_max_ms", ">", 1000)])

        async def save_evaluation(self, ev):
            pass

    sink = RecordingSink()
    worker = CallEvaluator(Store(), None, experiments=sink)
    while await worker.run_once():
        pass

    assert sink.conversions == [
        (CALL_PASSED, "caller-7", {"flag": "agent_demo", "version": "v1", "call_id": "a"}),
        (CALL_FAILED, "b", {"flag": "agent_demo", "version": "v2", "call_id": "b"}),
    ]


def test_experiments_are_off_unless_enabled():
    assert isinstance(build_experiments(Settings(_env_file=None, flag_provider="none")), NoExperiments)


def test_enabling_experiments_without_a_flagsmith_server_key_is_refused_at_startup():
    with pytest.raises(ValueError, match="PROMPTSMITH_FLAGSMITH_ENVIRONMENT_KEY"):
        build_experiments(Settings(_env_file=None, flag_provider="flagsmith", experiments=True))


def test_the_flagsmith_sink_needs_a_server_side_key():
    from promptsmith.adapters.experiments.flagsmith import FlagsmithExperiments

    with pytest.raises(ValueError, match="server-side"):
        FlagsmithExperiments(environment_key="client-key", api_url="http://x/api/v1/", events_url="http://x/api/")
