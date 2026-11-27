"""Pick the prompt version for a turn. Never raises: falls back to a safe default."""

from __future__ import annotations

import logging
import time

from promptsmith.core.agents import flag_key, normalize_agent_id
from promptsmith.core.models import CallContext, PromptVariant, Resolution
from promptsmith.core.ports import FlagEvaluator

log = logging.getLogger(__name__)

INVALID_AGENT = "(invalid agent)"


class VariantResolver:
    def __init__(self, evaluator: FlagEvaluator, fallback: PromptVariant):
        self._evaluator = evaluator
        self._fallback = fallback
        self._fallback_payload = fallback.to_payload()

    def flag_key_for(self, context: CallContext) -> str:
        """The calling agent's flag, or ``INVALID_AGENT`` for an unusable agent ID."""
        try:
            return flag_key(normalize_agent_id(context.agent_id))
        except ValueError:
            return INVALID_AGENT

    def resolve(self, context: CallContext) -> Resolution:
        start = time.perf_counter_ns()
        key = self.flag_key_for(context)
        try:
            if key == INVALID_AGENT:
                raise ValueError(f"invalid agent id {context.agent_id!r}")
            result = self._evaluator.evaluate(key, context, self._fallback_payload)
            if result.error:
                raise LookupError(result.error)
            variant, reason, error = PromptVariant.from_payload(result.value), result.reason, None
        except Exception as exc:  # the call must go on whatever the flag system does
            variant, reason, error = self._fallback, "FALLBACK", f"{type(exc).__name__}: {exc}"
            log.warning("%s fell back to the default prompt: %s", key, error)
        eval_us = (time.perf_counter_ns() - start) // 1000
        return Resolution(variant, key, reason, eval_us, error)
