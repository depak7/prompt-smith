"""FlagEvaluator over OpenFeature: works with any OpenFeature provider.

Vendor wiring lives in sibling modules (``flagsmith.py``); nothing here knows
which vendor is behind the provider.
"""

from __future__ import annotations

import uuid
from collections.abc import Callable, Mapping
from typing import Any

from openfeature import api
from openfeature.evaluation_context import EvaluationContext
from openfeature.provider import FeatureProvider

from promptsmith.core.models import CallContext, FlagResult


def _reason(reason: Any) -> str:
    """Normalise provider reasons: enum members, or strings like 'SPLIT; weight=50.0'."""
    text = str(getattr(reason, "value", reason) or "UNKNOWN")
    return text.split(";", 1)[0].strip() or "UNKNOWN"


class OpenFeatureEvaluator:
    def __init__(
        self,
        provider: FeatureProvider,
        *,
        ready_check: Callable[[], bool] = lambda: True,
        extra_attributes: Mapping[str, Any] | None = None,
        on_refresh: Callable[[], None] = lambda: None,
        on_close: Callable[[], None] = lambda: None,
    ):
        """
        :param ready_check: False while the provider has no flag data. While not
            ready, ``evaluate`` returns an error result *without touching the
            provider*, so a cold or unreachable flag service never adds latency.
        :param extra_attributes: provider-specific directives merged into every context.
        """
        domain = f"promptsmith-{uuid.uuid4().hex[:8]}"
        api.set_provider(provider, domain=domain)
        self._client = api.get_client(domain=domain)
        self._ready_check = ready_check
        self._extra = dict(extra_attributes or {})
        self._on_refresh = on_refresh
        self._on_close = on_close

    def ready(self) -> bool:
        return self._ready_check()

    def evaluate(self, flag_key: str, context: CallContext, default: Mapping[str, Any]) -> FlagResult:
        if not self.ready():
            return FlagResult(value=default, error="flag provider not ready")
        ctx = EvaluationContext(targeting_key=context.targeting_key, attributes={**context.attributes(), **self._extra})
        details = self._client.get_object_details(flag_key, dict(default), ctx)
        return FlagResult(
            value=details.value,
            reason=_reason(details.reason),
            error=(details.error_message or str(details.error_code)) if details.error_code else None,
        )

    def refresh(self) -> None:
        self._on_refresh()

    def close(self) -> None:
        self._on_close()
