"""Experiment events: the do-nothing default, and the call-outcome events the core emits.

The core only knows the ``ExperimentSink`` port. ``adapters/experiments`` holds the Flagsmith one.
"""

from __future__ import annotations

from collections.abc import Mapping
from typing import Any

CALL_PASSED = "call_passed"
CALL_FAILED = "call_failed"


class NoExperiments:
    """experiments disabled: every call is a no-op."""

    def expose(self, flag_key: str, identity: str) -> None:
        pass

    def convert(
        self, event: str, identity: str, *, value: float | None = None, metadata: Mapping[str, Any] | None = None
    ) -> None:
        pass

    def close(self) -> None:
        pass
