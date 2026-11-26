"""Asymmetric rollout governance.

A rollout moves one candidate variant of a flag through cohort stages
(e.g. internal -> beta_users) and then into general traffic:

- Rollback is automatic: if the candidate's rolling pass rate drops below the
  flag's bar, its cohort overrides are removed and its general traffic goes back
  to the baseline. The baseline is never rolled back.
- Expansion needs a human: when the candidate keeps passing, a promotion request
  is queued; only an approval moves it to the next stage. Going general, the
  approver picks the % of general traffic; at 100% the candidate becomes the
  new baseline.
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

GENERAL = "general"


class GovernanceError(ValueError):
    """Invalid request (maps to HTTP 4xx)."""


@dataclass(frozen=True, slots=True)
class RolloutPolicy:
    stages: Sequence[str] = ("internal", "beta_users")  # cohorts before general traffic
    rollback_min_calls: int = 20
    rollback_pass_rate: float = 0.80  # roll back below this
    promote_min_calls: int = 50
    promote_pass_rate: float = 0.95  # ask for promotion at or above this


@dataclass(frozen=True, slots=True)
class Rollout:
    id: int
    flag_key: str
    version: str
    baseline: str
    stages: Sequence[str]
    stage: str  # a cohort from ``stages``, or GENERAL
    general_percent: float
    status: str  # active | rolled_back | completed
    started_at: datetime
    stage_started_at: datetime

    def next_stage(self) -> str:
        if self.stage == GENERAL:
            return GENERAL
        i = list(self.stages).index(self.stage)
        return self.stages[i + 1] if i + 1 < len(self.stages) else GENERAL

    def cohorts_reached(self) -> list[str]:
        if self.stage == GENERAL:
            return list(self.stages)
        return list(self.stages[: list(self.stages).index(self.stage) + 1])


@dataclass(frozen=True, slots=True)
class PromotionRequest:
    id: int
    rollout_id: int
    flag_key: str
    version: str
    from_stage: str
    to_stage: str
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

    async def create_rollout(self, flag_key: str, version: str, baseline: str, stages: Sequence[str]) -> Rollout: ...

    async def update_rollout(self, rollout: Rollout, *, reset_stage_clock: bool = False) -> Rollout: ...

    async def recent_results(self, flag_key: str, version: str, since: datetime, limit: int) -> list[bool]:
        """Pass/fail of the newest evaluated calls of this variant started since ``since``."""
        ...

    async def pending_request(self, rollout_id: int) -> PromotionRequest | None: ...

    async def get_request(self, request_id: int) -> PromotionRequest | None: ...

    async def create_request(self, rollout: Rollout, to_stage: str, pass_rate: float, calls: int) -> PromotionRequest: ...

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
        if not policy.stages:
            raise GovernanceError("no cohort stages configured for this flag")
        async with self._store.flag_lock(flag_key):
            if active := await self._store.active_rollout(flag_key):
                raise GovernanceError(f"rollout of {active.version!r} is already active on this flag")
            weights = await self._weights(flag_key)
            if version not in weights:
                raise GovernanceError(f"unknown version {version!r}")
            if weights[version] > 0:
                raise GovernanceError(f"{version!r} already serves {weights[version]:g}% of general traffic")
            baseline = max(weights, key=weights.get)  # the trusted prompt: most general traffic
            if baseline == version:
                raise GovernanceError(f"{version!r} is the baseline")
            rollout = await self._store.create_rollout(flag_key, version, baseline, list(policy.stages))
            await self._cp.set_cohort_override(flag_key, rollout.stage, await self._variant(flag_key, version))
            await self._store.add_event(rollout, "started", {"stage": rollout.stage, "baseline": baseline})
        await self._apply()
        return rollout

    async def approve(self, request_id: int, general_percent: float | None = None) -> Rollout:
        req = await self._get_pending(request_id)
        async with self._store.flag_lock(req.flag_key):
            req = await self._get_pending(request_id)  # re-check under the lock
            rollout = await self._store.get_rollout(req.rollout_id)
            if rollout is None or rollout.status != "active" or rollout.stage != req.from_stage:
                await self._store.set_request_status(req.id, "expired")
                raise GovernanceError("the rollout moved on since this request was made; it has expired")

            if req.to_stage != GENERAL:
                await self._cp.set_cohort_override(rollout.flag_key, req.to_stage, await self._variant(rollout.flag_key, rollout.version))
                rollout = await self._store.update_rollout(replace(rollout, stage=req.to_stage), reset_stage_clock=True)
            else:
                rollout = await self._go_general(rollout, general_percent)
            await self._store.set_request_status(req.id, "approved")
            await self._store.add_event(rollout, "promoted", {
                "request_id": req.id, "to_stage": req.to_stage, "general_percent": rollout.general_percent,
            })
        await self._apply()
        return rollout

    async def reject(self, request_id: int) -> None:
        req = await self._get_pending(request_id)
        async with self._store.flag_lock(req.flag_key):
            req = await self._get_pending(request_id)
            await self._store.set_request_status(req.id, "rejected")
            if rollout := await self._store.get_rollout(req.rollout_id):
                # Restart the evidence window so the same calls don't immediately re-request.
                await self._store.update_rollout(rollout, reset_stage_clock=True)
                await self._store.add_event(rollout, "promotion_rejected", {"request_id": req.id})

    # ----------------------------------------------------------------- governor

    def start(self) -> None:
        self._task = asyncio.create_task(self._loop())

    def stop(self) -> None:
        if self._task:
            self._task.cancel()

    async def tick(self) -> None:
        """Check every active rollout once: roll back failures, request promotions."""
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
            await self._rollback(rollout, _rate(recent), len(recent), policy)
            return True

        if await self._store.pending_request(rollout.id):
            return False
        evidence = await self._store.recent_results(
            rollout.flag_key, rollout.version, rollout.stage_started_at, policy.promote_min_calls
        )
        if len(evidence) >= policy.promote_min_calls and _rate(evidence) >= policy.promote_pass_rate:
            req = await self._store.create_request(rollout, rollout.next_stage(), _rate(evidence), len(evidence))
            await self._store.add_event(rollout, "promotion_requested", {
                "request_id": req.id, "to_stage": req.to_stage, "pass_rate": req.pass_rate, "calls": req.calls,
            })
        return False

    async def _rollback(self, rollout: Rollout, rate: float, calls: int, policy: RolloutPolicy) -> None:
        for cohort in rollout.cohorts_reached():
            await self._cp.set_cohort_override(rollout.flag_key, cohort, None)
        weights = await self._weights(rollout.flag_key)
        if weights.get(rollout.version, 0) > 0:
            weights[rollout.baseline] = weights.get(rollout.baseline, 0) + weights[rollout.version]
            weights[rollout.version] = 0.0
            await self._cp.set_weights(rollout.flag_key, weights)
        if pending := await self._store.pending_request(rollout.id):
            await self._store.set_request_status(pending.id, "expired")
        rollout = await self._store.update_rollout(replace(rollout, status="rolled_back", general_percent=0.0))
        await self._store.add_event(rollout, "rolled_back", {
            "pass_rate": round(rate, 3), "calls": calls, "threshold": policy.rollback_pass_rate,
            "traffic_to": rollout.baseline,
        })
        log.warning("rolled back %s on %s: pass rate %.0f%% over %d calls",
                    rollout.version, rollout.flag_key, rate * 100, calls)

    async def _go_general(self, rollout: Rollout, percent: float | None) -> Rollout:
        if percent is None or not 0 < percent <= 100:
            raise GovernanceError("going general needs general_percent between 0 and 100")
        weights = await self._weights(rollout.flag_key)
        movable = weights.get(rollout.baseline, 0) + weights.get(rollout.version, 0)
        if percent > movable + 0.01:
            raise GovernanceError(f"only {movable:g}% can move (baseline + candidate); other variants hold the rest")
        weights[rollout.version] = percent
        weights[rollout.baseline] = movable - percent
        await self._cp.set_weights(rollout.flag_key, weights)
        if percent < 100:
            return await self._store.update_rollout(
                replace(rollout, stage=GENERAL, general_percent=percent), reset_stage_clock=True
            )
        # Fully rolled out: cohort overrides are no longer needed; the candidate is the new baseline.
        for cohort in rollout.stages:
            await self._cp.set_cohort_override(rollout.flag_key, cohort, None)
        rollout = await self._store.update_rollout(replace(rollout, stage=GENERAL, general_percent=100.0, status="completed"))
        await self._store.add_event(rollout, "completed", {"new_baseline": rollout.version})
        return rollout

    # ------------------------------------------------------------------ helpers

    async def _get_pending(self, request_id: int) -> PromotionRequest:
        req = await self._store.get_request(request_id)
        if req is None:
            raise GovernanceError(f"unknown promotion request {request_id}")
        if req.status != "pending":
            raise GovernanceError(f"promotion request {request_id} is already {req.status}")
        return req

    async def _weights(self, flag_key: str) -> dict[str, float]:
        return {s.variant.version: s.weight for s in await self._cp.get_variants(flag_key)}

    async def _variant(self, flag_key: str, version: str):
        for state in await self._cp.get_variants(flag_key):
            if state.variant.version == version:
                return state.variant
        raise GovernanceError(f"unknown version {version!r}")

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

