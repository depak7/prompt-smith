"""Per-call pinning: every turn of a call gets the variant chosen on its first turn,
even if weights or prompt text change mid-call."""

from __future__ import annotations

import asyncio
import logging
import time
from collections import OrderedDict
from dataclasses import replace

from promptsmith.core.experiments import NoExperiments
from promptsmith.core.models import CallContext, PromptVariant, Resolution
from promptsmith.core.ports import CallStore, ExperimentSink
from promptsmith.core.resolver import VariantResolver

log = logging.getLogger(__name__)


class PinningResolver:
    def __init__(
        self,
        resolver: VariantResolver,
        store: CallStore | None,
        *,
        cache_size: int = 50_000,
        store_timeout_s: float = 0.2,
        experiments: ExperimentSink | None = None,
    ):
        """Without a store (no database configured) every turn is resolved fresh."""
        self._resolver = resolver
        self._store = store
        self._experiments = experiments or NoExperiments()
        self._cache: OrderedDict[str, PromptVariant] = OrderedDict()
        self._cache_size = cache_size
        self._timeout = store_timeout_s

    def forget(self, call_id: str) -> None:
        self._cache.pop(call_id, None)

    async def resolve(self, context: CallContext) -> Resolution:
        call_id = context.call_id
        if call_id is None or self._store is None:
            return self._resolver.resolve(context)

        start = time.perf_counter_ns()
        if (pinned := self._cache.get(call_id)) is not None:
            self._cache.move_to_end(call_id)
            return self._pinned(context, pinned, start)

        fresh = self._resolver.resolve(context)
        try:
            pinned = await asyncio.wait_for(self._store.pin(context, fresh.flag_key, fresh.variant), self._timeout)
        except Exception as exc:  # store slow or down: serve the fresh variant, try pinning again next turn
            log.warning("could not pin call %s: %s: %s", call_id, type(exc).__name__, exc)
            return fresh

        self._cache[call_id] = pinned
        if len(self._cache) > self._cache_size:
            self._cache.popitem(last=False)
        if pinned == fresh.variant:  # this turn started the call
            if identity := context.targeting_key:  # the caller was just served this version: an experiment exposure
                self._experiments.expose(fresh.flag_key, identity)
            return replace(fresh, eval_us=(time.perf_counter_ns() - start) // 1000)
        return self._pinned(context, pinned, start)  # another replica pinned it first

    def _pinned(self, context: CallContext, variant: PromptVariant, start: int) -> Resolution:
        eval_us = (time.perf_counter_ns() - start) // 1000
        return Resolution(variant, self._resolver.flag_key_for(context), "PINNED", eval_us)
