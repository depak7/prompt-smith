"""Flagsmith Experimentation sink. Requires ``promptsmith[flagsmith]`` (flagsmith>=6.7.0).

Exposure: ``get_experiment_flag`` evaluates the agent's flag for the caller and records the exposure when
the caller is enrolled in a running experiment (it records nothing otherwise). Conversion: ``track_event``.
Flagsmith joins the two per identity and deduplicates exposures, so repeating either is safe.

Events are batched by the SDK and sent in the background; nothing here blocks a live turn.
"""

from __future__ import annotations

import logging
from collections import OrderedDict
from collections.abc import Mapping
from concurrent.futures import ThreadPoolExecutor
from typing import Any

from flagsmith import Flagsmith
from flagsmith.analytics import EventProcessorConfig

log = logging.getLogger(__name__)


class FlagsmithExperiments:
    def __init__(
        self,
        *,
        environment_key: str,
        api_url: str,
        events_url: str,
        flush_interval_seconds: float = 5.0,
        remember: int = 50_000,
    ):
        if not environment_key.startswith("ser."):
            raise ValueError("Flagsmith experiments need a server-side environment key (ser.…)")
        self._client = Flagsmith(
            environment_key=environment_key,
            api_url=api_url.rstrip("/") + "/",
            enable_local_evaluation=True,  # evaluate in-process; only the events go over the network
            environment_refresh_interval_seconds=10,
            request_timeout_seconds=3,
            enable_events=True,
            event_processor_config=EventProcessorConfig(events_api_url=events_url, flush_interval_seconds=flush_interval_seconds),
        )
        self._pool = ThreadPoolExecutor(max_workers=2, thread_name_prefix="experiments")
        self._seen: OrderedDict[tuple[str, str], None] = OrderedDict()
        self._remember = remember

    def expose(self, flag_key: str, identity: str) -> None:
        key = (flag_key, identity)
        if key in self._seen:
            return
        self._seen[key] = None
        if len(self._seen) > self._remember:
            self._seen.popitem(last=False)
        self._pool.submit(self._expose, flag_key, identity)

    def _expose(self, flag_key: str, identity: str) -> None:
        try:
            self._client.get_experiment_flag(flag_key, identity)
        except Exception:  # an experiment must never affect a call
            log.exception("could not record exposure for %s / %s", flag_key, identity)

    def convert(
        self, event: str, identity: str, *, value: float | None = None, metadata: Mapping[str, Any] | None = None
    ) -> None:
        self._pool.submit(self._convert, event, identity, value, dict(metadata or {}))

    def _convert(self, event: str, identity: str, value: float | None, metadata: dict[str, Any]) -> None:
        try:
            self._client.track_event(event, identifier=identity, value=value, metadata=metadata or None)
        except Exception:
            log.exception("could not record %s for %s", event, identity)

    def close(self) -> None:
        self._pool.shutdown(wait=True)
        try:
            self._client.flush_events()  # send what is still buffered
        finally:
            self._client.close()
