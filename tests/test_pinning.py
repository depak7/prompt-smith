import asyncio

import pytest

from promptsmith.core.models import CallContext, PromptVariant
from promptsmith.core.pinning import PinningResolver
from promptsmith.core.resolver import VariantResolver
from tests.conftest import static_evaluator

FALLBACK = PromptVariant("fallback")


class MemoryCalls:
    def __init__(self):
        self.pins: dict[str, PromptVariant] = {}
        self.calls = 0

    async def pin(self, context, flag_key, variant):
        self.calls += 1
        return self.pins.setdefault(context.call_id, variant)


class ChangingFlag:
    """Resolver whose flag value can be changed between turns (like a weight change)."""

    def __init__(self, version="v1"):
        self.version = version

    def resolver(self):
        flag = self

        class Evaluator:
            def evaluate(self, key, ctx, default):
                return static_evaluator({key: {"version": flag.version, "system_prompt": flag.version}}).evaluate(key, ctx, default)

            def ready(self):
                return True

        return VariantResolver(Evaluator(), "ps_prompt", FALLBACK)


async def test_call_keeps_its_variant_when_the_flag_changes():
    flag, store = ChangingFlag("v1"), MemoryCalls()
    pinning = PinningResolver(flag.resolver(), store)
    ctx = CallContext(call_id="c1")

    first = await pinning.resolve(ctx)
    flag.version = "v2"  # weights changed mid-call
    later = [await pinning.resolve(ctx) for _ in range(3)]

    assert first.variant.version == "v1" and first.reason == "STATIC"
    assert {r.variant.version for r in later} == {"v1"} and {r.reason for r in later} == {"PINNED"}
    assert store.calls == 1  # later turns come from the in-process cache
    assert (await pinning.resolve(CallContext(call_id="c2"))).variant.version == "v2"  # new calls see the change


async def test_variant_pinned_by_another_replica_wins():
    store = MemoryCalls()
    store.pins["c1"] = PromptVariant("v-other", system_prompt="chosen elsewhere")
    res = await PinningResolver(ChangingFlag("v1").resolver(), store).resolve(CallContext(call_id="c1"))
    assert (res.variant.version, res.reason) == ("v-other", "PINNED")


async def test_store_failure_serves_fresh_variant_and_retries():
    class Down(MemoryCalls):
        fail = True

        async def pin(self, *a):
            if self.fail:
                raise ConnectionError("db down")
            return await super().pin(*a)

    store = Down()
    pinning = PinningResolver(ChangingFlag("v1").resolver(), store)
    assert (await pinning.resolve(CallContext(call_id="c1"))).reason == "STATIC"
    store.fail = False
    await pinning.resolve(CallContext(call_id="c1"))
    assert store.pins == {"c1": PromptVariant("v1", system_prompt="v1")}  # pinned once the store recovered


async def test_slow_store_times_out():
    class Slow(MemoryCalls):
        async def pin(self, *a):
            await asyncio.sleep(5)

    res = await PinningResolver(ChangingFlag().resolver(), Slow(), store_timeout_s=0.05).resolve(CallContext(call_id="c1"))
    assert res.variant.version == "v1"


@pytest.mark.parametrize("store", [None, MemoryCalls()])
async def test_no_pinning_without_call_id_or_store(store):
    flag = ChangingFlag("v1")
    pinning = PinningResolver(flag.resolver(), store)
    ctx = CallContext(call_id="c1" if store is None else None, user_id="u")
    await pinning.resolve(ctx)
    flag.version = "v2"
    assert (await pinning.resolve(ctx)).variant.version == "v2"


async def test_forget_and_cache_eviction():
    store = MemoryCalls()
    pinning = PinningResolver(ChangingFlag().resolver(), store, cache_size=2)
    for call in ("a", "b", "c"):
        await pinning.resolve(CallContext(call_id=call))
    await pinning.resolve(CallContext(call_id="a"))  # evicted: asks the store again
    pinning.forget("c")
    await pinning.resolve(CallContext(call_id="c"))
    assert store.calls == 5


async def test_turn_records_the_callers_latest_message(make_client, recorder):
    body = {"model": "m", "messages": [
        {"role": "user", "content": "first"}, {"role": "assistant", "content": "ok"},
        {"role": "user", "content": [{"type": "text", "text": "second"}, {"type": "text", "text": "part"}]},
    ]}
    await make_client().post("/v1/chat/completions", json=body)
    assert recorder.turns[-1].user_text == "second part"
