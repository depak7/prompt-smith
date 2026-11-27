"""Percentage canary rollouts with asymmetric governance.

A rollout gives one new version of an agent a growing share of that agent's
callers, one step at a time (e.g. 5% -> 25% -> 50% -> 100%). The trusted version
keeps the rest.

- Stepping back is automatic: if the new version's pass rate drops below the
  agent's bar, its share goes back to the trusted version at once.
- Growing needs a human: when the new version keeps passing, an approval request
  for the next step is queued; only an approval applies it. At 100% the new
  version becomes the trusted version.
"""

from __future__ import annotations

import asyncio
import logging
from collections.abc import Sequence
from contextlib import AbstractAsyncContextManager
from dataclasses import dataclass, replace
from datetime import datetime
from typing import Protocol

from promptsmith.core.ports import RolloutControlPlane

log = logging.getLogger(__name__)


class GovernanceError(ValueError):
    """Invalid request (maps to HTTP 4xx)."""


@dataclass(frozen=True, slots=True)
class RolloutPolicy:
    steps: Sequence[float] = (5, 25, 50, 100)  # share of callers at each step; ends at 100
    rollback_min_calls: int = 20
    rollback_pass_rate: float = 0.80  # step back below this
    promote_min_calls: int = 50
    promote_pass_rate: float = 0.95  # ask to grow at or above this


@dataclass(frozen=True, slots=True)
class Rollout:
    id: int
    flag_key: str
    version: str  # the new version being rolled out
    trusted: str  # the version that keeps the rest of the callers
    steps: Sequence[float]
    percent: float  # current share of callers on the new version
    status: str  # active | rolled_back | completed
    started_at: datetime
    step_started_at: datetime

    def next_percent(self) -> float | None:
        return next((s for s in self.steps if s > self.percent), None)


@dataclass(frozen=True, slots=True)
class PromotionRequest:
    id: int
    rollout_id: int
    flag_key: str
    version: str
    from_percent: float
    to_percent: float
    pass_rate: float
    calls: int
    status: str  # pending | approved | rejected | expired
    created_at: datetime


class RolloutStore(Protocol):
    def flag_lock(self, flag_key: str) -> AbstractAsyncContextManager[None]:
        """Mutual exclusion per flag across replicas (governor ticks and admin actions)."""
        ...

    async def get_policy(self, flag_key: str) -> RolloutPolicy: ...

    async def active_rollouts(self) -> list[Rollout]: ...

    async def get_rollout(self, rollout_id: int) -> Rollout | None: ...

    async def active_rollout(self, flag_key: str) -> Rollout | None: ...

    async def create_rollout(self, flag_key: str, version: str, trusted: str, steps: Sequence[float], percent: float) -> Rollout: ...

    async def update_rollout(self, rollout: Rollout, *, reset_step_clock: bool = False) -> Rollout: ...

    async def recent_results(self, flag_key: str, version: str, since: datetime, limit: int) -> list[bool]:
        """Pass/fail of the newest evaluated calls of this version started since ``since``."""
        ...

    async def pending_request(self, rollout_id: int) -> PromotionRequest | None: ...

    async def get_request(self, request_id: int) -> PromotionRequest | None: ...

    async def create_request(self, rollout: Rollout, to_percent: float, pass_rate: float, calls: int) -> PromotionRequest: ...

    async def set_request_status(self, request_id: int, status: str) -> None: ...

    async def add_event(self, rollout: Rollout, event: str, detail: dict) -> None: ...


class Governor:
    def __init__(self, store: RolloutStore, control_plane: RolloutControlPlane, *, refresh=None, tick_s: float = 15):
        """``refresh`` reloads this replica's flags after a change (others poll)."""
        self._store, self._cp = store, control_plane
        self._refresh = refresh or (lambda: None)
        self._tick_s = tick_s
        self._task: asyncio.Task | None = None

    # ------------------------------------------------------------ admin actions

    async def start_rollout(self, flag_key: str, version: str) -> Rollout:
        policy = await self._store.get_policy(flag_key)
        first = policy.steps[0]
        async with self._store.flag_lock(flag_key):
            if active := await self._store.active_rollout(flag_key):
                raise GovernanceError(f"{active.version} is already being rolled out; finish or stop it first")
            weights = await self._weights(flag_key)
            if version not in weights:
                raise GovernanceError(f"unknown version {version!r}")
            if weights[version] > 0:
                raise GovernanceError(f"{version} already reaches {weights[version]:g}% of callers")
            trusted = max(weights, key=weights.get)  # the version most callers hear today
            if weights[trusted] < first:
                raise GovernanceError(f"{trusted} only has {weights[trusted]:g}% of callers to share")
            weights[version], weights[trusted] = first, weights[trusted] - first
            await self._cp.set_weights(flag_key, weights)
            rollout = await self._store.create_rollout(flag_key, version, trusted, list(policy.steps), first)
            await self._store.add_event(rollout, "started", {"percent": first, "trusted": trusted})
        await self._apply()
        return rollout

    async def approve(self, request_id: int) -> Rollout:
        req = await self._get_pending(request_id)
        async with self._store.flag_lock(req.flag_key):
            req = await self._get_pending(request_id)  # re-check under the lock
            rollout = await self._store.get_rollout(req.rollout_id)
            if rollout is None or rollout.status != "active" or rollout.percent != req.from_percent:
                await self._store.set_request_status(req.id, "expired")
                raise GovernanceError("the rollout changed since this request was made; it has expired")
            rollout = await self._move_to(rollout, req.to_percent)
            await self._store.set_request_status(req.id, "approved")
            await self._store.add_event(rollout, "grown", {"request_id": req.id, "percent": req.to_percent})
            if rollout.status == "completed":
                await self._store.add_event(rollout, "completed", {"trusted": rollout.version})
        await self._apply()
        return rollout

    async def reject(self, request_id: int) -> None:
        req = await self._get_pending(request_id)
        async with self._store.flag_lock(req.flag_key):
            req = await self._get_pending(request_id)
            await self._store.set_request_status(req.id, "rejected")
            if rollout := await self._store.get_rollout(req.rollout_id):
                # Restart the evidence window so the same calls don't immediately re-request.
                await self._store.update_rollout(rollout, reset_step_clock=True)
                await self._store.add_event(rollout, "not_yet", {"request_id": req.id, "percent": req.to_percent})

    async def stop(self, flag_key: str) -> Rollout:
        """A human stops the rollout: same effect as an automatic step back."""
        async with self._store.flag_lock(flag_key):
            rollout = await self._store.active_rollout(flag_key)
            if rollout is None:
                raise GovernanceError("nothing is being rolled out")
            rollout = await self._step_back(rollout, "stopped", {})
        await self._apply()
        return rollout

    # ----------------------------------------------------------------- governor

    def start(self) -> None:
        self._task = asyncio.create_task(self._loop())

    def stop_loop(self) -> None:
        if self._task:
            self._task.cancel()

    async def tick(self) -> None:
        """Check every active rollout once: step back on failure, ask to grow on success."""
        changed = False
        for rollout in await self._store.active_rollouts():
            try:
                async with self._store.flag_lock(rollout.flag_key):
                    current = await self._store.get_rollout(rollout.id)
                    if current is not None and current.status == "active":
                        changed |= await self._check(current)
            except Exception:
                log.exception("governor failed on rollout %s", rollout.id)
        if changed:
            await self._apply()

    async def _check(self, rollout: Rollout) -> bool:
        policy = await self._store.get_policy(rollout.flag_key)
        recent = await self._store.recent_results(
            rollout.flag_key, rollout.version, rollout.started_at, policy.rollback_min_calls
        )
        if len(recent) >= policy.rollback_min_calls and _rate(recent) < policy.rollback_pass_rate:
            await self._step_back(rollout, "stepped_back", {
                "pass_rate": round(_rate(recent), 3), "calls": len(recent), "bar": policy.rollback_pass_rate,
            })
            return True

        target = rollout.next_percent()
        if target is None or await self._store.pending_request(rollout.id):
            return False
        evidence = await self._store.recent_results(
            rollout.flag_key, rollout.version, rollout.step_started_at, policy.promote_min_calls
        )
        if len(evidence) >= policy.promote_min_calls and _rate(evidence) >= policy.promote_pass_rate:
            req = await self._store.create_request(rollout, target, _rate(evidence), len(evidence))
            await self._store.add_event(rollout, "ready", {
                "request_id": req.id, "percent": target, "pass_rate": round(req.pass_rate, 3), "calls": req.calls,
            })
        return False

    # ------------------------------------------------------------------ helpers

    async def _move_to(self, rollout: Rollout, percent: float) -> Rollout:
        weights = await self._weights(rollout.flag_key)
        movable = weights.get(rollout.trusted, 0) + weights.get(rollout.version, 0)
        if percent > movable + 0.01:
            raise GovernanceError(f"only {movable:g}% of callers can move; other versions hold the rest")
        weights[rollout.version], weights[rollout.trusted] = percent, movable - percent
        await self._cp.set_weights(rollout.flag_key, weights)
        status = "completed" if percent >= 100 else "active"
        return await self._store.update_rollout(replace(rollout, percent=percent, status=status), reset_step_clock=True)

    async def _step_back(self, rollout: Rollout, event: str, detail: dict) -> Rollout:
        weights = await self._weights(rollout.flag_key)
        if weights.get(rollout.version, 0) > 0:
            weights[rollout.trusted] = weights.get(rollout.trusted, 0) + weights[rollout.version]
            weights[rollout.version] = 0.0
            await self._cp.set_weights(rollout.flag_key, weights)
        if pending := await self._store.pending_request(rollout.id):
            await self._store.set_request_status(pending.id, "expired")
        rollout = await self._store.update_rollout(replace(rollout, status="rolled_back", percent=0.0))
        await self._store.add_event(rollout, event, {**detail, "callers_back_to": rollout.trusted})
        log.warning("rollout of %s on %s ended (%s): %s", rollout.version, rollout.flag_key, event, detail)
        return rollout

    async def _get_pending(self, request_id: int) -> PromotionRequest:
        req = await self._store.get_request(request_id)
        if req is None:
            raise GovernanceError(f"unknown approval request {request_id}")
        if req.status != "pending":
            raise GovernanceError(f"approval request {request_id} is already {req.status}")
        return req

    async def _weights(self, flag_key: str) -> dict[str, float]:
        return {s.variant.version: s.weight for s in await self._cp.get_variants(flag_key)}

    async def _apply(self) -> None:
        await asyncio.to_thread(self._refresh)

    async def _loop(self) -> None:
        while True:
            await asyncio.sleep(self._tick_s)
            try:
                await self.tick()
            except Exception:
                log.exception("governor tick failed")


def _rate(results: Sequence[bool]) -> float:
    return sum(results) / len(results)
