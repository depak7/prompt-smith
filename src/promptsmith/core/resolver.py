"""Pick the prompt variant for a turn. Never raises: falls back to a safe default."""

from __future__ import annotations

import logging
import time

from promptsmith.core.models import CallContext, PromptVariant, Resolution
from promptsmith.core.ports import FlagEvaluator

log = logging.getLogger(__name__)


class VariantResolver:
    def __init__(self, evaluator: FlagEvaluator, flag_key: str, fallback: PromptVariant):
        self._evaluator = evaluator
        self.flag_key = flag_key
        self._fallback = fallback
        self._fallback_payload = fallback.to_payload()

    def resolve(self, context: CallContext) -> Resolution:
        start = time.perf_counter_ns()
        try:
            result = self._evaluator.evaluate(self.flag_key, context, self._fallback_payload)
            if result.error:
                raise LookupError(result.error)
            variant, reason, error = PromptVariant.from_payload(result.value), result.reason, None
        except Exception as exc:  # the call must go on whatever the flag system does
            variant, reason, error = self._fallback, "FALLBACK", f"{type(exc).__name__}: {exc}"
            log.warning("flag %s fell back to default variant: %s", self.flag_key, error)
        eval_us = (time.perf_counter_ns() - start) // 1000
        return Resolution(variant, self.flag_key, reason, eval_us, error)
