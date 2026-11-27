"""Flagsmith wiring for the OpenFeature evaluator. Requires ``promptsmith[flagsmith]``."""

from __future__ import annotations

import json
from collections.abc import Callable, Mapping
from typing import Any

from flagsmith import Flagsmith
from flagsmith.models import DefaultFlag
from openfeature_flagsmith.provider import FlagsmithProvider

from promptsmith.adapters.flags.openfeature import OpenFeatureEvaluator


def flagsmith_evaluator(
    *,
    environment_key: str,
    api_url: str,
    fallback_for: Callable[[str], Mapping[str, Any] | None],
    refresh_interval_seconds: float = 10,
    request_timeout_seconds: int = 3,
) -> OpenFeatureEvaluator:
    """Local-evaluation Flagsmith: the environment document is polled in the
    background and every evaluation runs in-process (no network per turn).
    Needs a server-side environment key (``ser.…``).
    """
    if not environment_key.startswith("ser."):
        raise ValueError("Flagsmith local evaluation needs a server-side environment key (ser.…)")

    def default_flag_handler(feature_name: str) -> DefaultFlag:
        payload = fallback_for(feature_name)
        return DefaultFlag(enabled=payload is not None, value=json.dumps(payload) if payload else None)

    client = Flagsmith(
        environment_key=environment_key,
        api_url=api_url.rstrip("/") + "/",
        enable_local_evaluation=True,
        environment_refresh_interval_seconds=refresh_interval_seconds,
        request_timeout_seconds=request_timeout_seconds,
        default_flag_handler=default_flag_handler,
    )
    return OpenFeatureEvaluator(
        FlagsmithProvider(client=client),
        # Without a loaded environment document the SDK silently falls back to a
        # remote API call (10 s timeout) per evaluation. Never on the hot path.
        ready_check=lambda: getattr(client, "_local_evaluation", None) is not None,
        # Don't persist one Flagsmith identity per phone call.
        extra_attributes={"transient": True},
        on_refresh=client.update_environment,
        on_close=client.close,
    )
