"""Admin API (Bearer PROMPTSMITH_ADMIN_API_KEY).

Prompt registry (reads/writes go straight to the flag system):
    GET  /admin/flags/{flag_key}/versions             list versions with weights
    PUT  /admin/flags/{flag_key}/versions/{version}   create or overwrite a version
    PUT  /admin/flags/{flag_key}/weights              {"v1": 70, "v2": 30}
Evaluation (Postgres):
    GET  /admin/flags/{flag_key}/eval-config          thresholds, judge criteria, judge sample %, rollout policy
    PUT  /admin/flags/{flag_key}/eval-config
    GET  /admin/calls/{call_id}                       one call with its metrics and verdict
Dashboard:
    GET  /admin/flags                                 flags with calls or an eval config
    GET  /admin/metrics-catalog                       rule metrics that thresholds can use
    GET  /admin/flags/{flag_key}/metrics?hours=24     per-variant pass rate and metrics
    GET  /admin/flags/{flag_key}/calls?failed=true    recent evaluated calls
Rollouts (Postgres + flag system):
    POST /admin/flags/{flag_key}/rollouts             {"version": "v2"}: give it the first step's share of callers
    POST /admin/flags/{flag_key}/rollouts/stop        stop: its callers go back to the trusted version
    GET  /admin/flags/{flag_key}/rollouts             recent rollouts with their audit trail
    GET  /admin/promotions?status=pending             promotion requests waiting for sign-off
    POST /admin/promotions/{id}/approve               grow to the next step
    POST /admin/promotions/{id}/reject
"""

from __future__ import annotations

import asyncio
import hmac
import logging
from dataclasses import asdict
from typing import TYPE_CHECKING, Literal

from fastapi import APIRouter, Depends, HTTPException, Request
from pydantic import BaseModel, Field, field_validator

from promptsmith.core.evaluation import RULE_METRICS
from promptsmith.core.governance import Governor, GovernanceError
from promptsmith.core.models import PromptVariant
from promptsmith.core.registry import PromptRegistry, RegistryError

if TYPE_CHECKING:
    from promptsmith.adapters.store.postgres import PostgresStore
    from promptsmith.bootstrap import Container

log = logging.getLogger(__name__)
router = APIRouter()


class VersionBody(BaseModel):
    system_prompt: str | None = None
    model: str | None = None
    temperature: float | None = Field(default=None, ge=0, le=2)
    max_tokens: int | None = Field(default=None, gt=0)


class CriterionBody(BaseModel):
    key: str = Field(pattern=r"^[a-z0-9_]{1,50}$")
    question: str = Field(min_length=5, max_length=500)


class ThresholdBody(BaseModel):
    metric: str
    op: Literal[">", ">=", "<", "<="]
    value: float

    @field_validator("metric")
    @classmethod
    def _known(cls, metric: str) -> str:
        if metric not in RULE_METRICS:
            raise ValueError(f"unknown metric; choose one of: {', '.join(RULE_METRICS)}")
        return metric


class RolloutPolicyBody(BaseModel):
    steps: list[float] = [5, 25, 50, 100]  # share of callers at each step
    rollback_min_calls: int = Field(default=20, ge=1)
    rollback_pass_rate: float = Field(default=0.80, ge=0, le=1)
    promote_min_calls: int = Field(default=50, ge=1)
    promote_pass_rate: float = Field(default=0.95, ge=0, le=1)

    @field_validator("steps")
    @classmethod
    def _increasing_to_100(cls, steps: list[float]) -> list[float]:
        if not steps or steps[-1] != 100 or any(not 0 < s <= 100 for s in steps) or steps != sorted(set(steps)):
            raise ValueError("steps must be increasing percentages between 0 and 100, ending at 100")
        return steps


class EvalConfigBody(BaseModel):
    judge_sample_percent: float = Field(default=100, ge=0, le=100)
    criteria: list[CriterionBody] = []
    thresholds: list[ThresholdBody] = []
    rollout: RolloutPolicyBody = RolloutPolicyBody()

    @field_validator("criteria")
    @classmethod
    def _unique(cls, criteria: list[CriterionBody]) -> list[CriterionBody]:
        if len({c.key for c in criteria}) != len(criteria):
            raise ValueError("criterion keys must be unique")
        return criteria


class StartRolloutBody(BaseModel):
    version: str


# ------------------------------------------------------------------ helpers


def _admin(request: Request) -> Container:
    container = request.app.state.container
    key = container.settings.admin_api_key
    if not key:
        raise HTTPException(404, "admin API is disabled (PROMPTSMITH_ADMIN_API_KEY not set)")
    token = (request.headers.get("authorization") or "").removeprefix("Bearer ").strip()
    if not hmac.compare_digest(token, key):
        raise HTTPException(401, "invalid admin API key")
    return container


def _registry(container: Container) -> PromptRegistry:
    if container.registry is None:
        raise HTTPException(404, "prompt registry is not enabled (PROMPTSMITH_CONTROL_PLANE=none)")
    return container.registry


def _store(container: Container) -> PostgresStore:
    if container.store is None:
        raise HTTPException(404, "call tracking is not enabled (PROMPTSMITH_DATABASE_URL not set)")
    return container.store


def _governor(container: Container) -> Governor:
    if container.governor is None:
        raise HTTPException(404, "rollouts need both PROMPTSMITH_DATABASE_URL and PROMPTSMITH_CONTROL_PLANE")
    return container.governor


async def _run(call):
    try:
        return await call
    except (RegistryError, GovernanceError) as exc:
        raise HTTPException(400, str(exc)) from exc
    except (RuntimeError, LookupError) as exc:  # flag system rejected or unreachable
        log.exception("control plane call failed")
        raise HTTPException(502, str(exc)) from exc


async def _apply(container: Container) -> None:
    """Serve the change from this replica now; other replicas pick it up on their next poll."""
    await asyncio.to_thread(container.evaluator.refresh)


# ---------------------------------------------------------- prompt registry


@router.get("/admin/flags/{flag_key}/versions")
async def list_versions(flag_key: str, container: Container = Depends(_admin)) -> list[dict]:
    states = await _run(_registry(container).list(flag_key))
    return [{**s.variant.to_payload(), "weight": s.weight} for s in states]


@router.put("/admin/flags/{flag_key}/versions/{version}")
async def save_version(flag_key: str, version: str, body: VersionBody, container: Container = Depends(_admin)) -> dict:
    variant = PromptVariant(version=version, **body.model_dump())
    await _run(_registry(container).save_version(flag_key, variant))
    await _apply(container)
    return variant.to_payload()


@router.put("/admin/flags/{flag_key}/weights")
async def set_weights(flag_key: str, weights: dict[str, float], container: Container = Depends(_admin)) -> dict:
    await _run(_registry(container).set_weights(flag_key, weights))
    await _apply(container)
    return weights


# --------------------------------------------------------------- evaluation


@router.get("/admin/flags/{flag_key}/eval-config")
async def get_eval_config(flag_key: str, container: Container = Depends(_admin)) -> dict:
    store = _store(container)
    config, policy = await store.get_eval_config(flag_key), await store.get_policy(flag_key)
    return EvalConfigBody(
        judge_sample_percent=config.judge_sample_percent,
        criteria=[CriterionBody(key=c.key, question=c.question) for c in config.criteria],
        thresholds=[ThresholdBody(metric=t.metric, op=t.op, value=t.value) for t in config.thresholds],
        rollout=RolloutPolicyBody(**{**asdict(policy), "steps": list(policy.steps)}),
    ).model_dump()


@router.put("/admin/flags/{flag_key}/eval-config")
async def put_eval_config(flag_key: str, body: EvalConfigBody, container: Container = Depends(_admin)) -> dict:
    if body.criteria and body.judge_sample_percent > 0 and not container.settings.judge_model:
        raise HTTPException(400, "judge criteria need a judge model: set PROMPTSMITH_JUDGE_MODEL")
    await _store(container).put_eval_config(flag_key, body.model_dump())
    return body.model_dump()


@router.get("/admin/calls/{call_id}")
async def get_call(call_id: str, container: Container = Depends(_admin)) -> dict:
    call = await _store(container).get_call(call_id)
    if call is None:
        raise HTTPException(404, f"unknown call {call_id!r}")
    return call


# ----------------------------------------------------------------- rollouts


@router.post("/admin/flags/{flag_key}/rollouts")
async def start_rollout(flag_key: str, body: StartRolloutBody, container: Container = Depends(_admin)) -> dict:
    rollout = await _run(_governor(container).start_rollout(flag_key, body.version))
    return {"id": rollout.id, "version": rollout.version, "trusted": rollout.trusted, "percent": rollout.percent}


@router.post("/admin/flags/{flag_key}/rollouts/stop")
async def stop_rollout(flag_key: str, container: Container = Depends(_admin)) -> dict:
    rollout = await _run(_governor(container).stop(flag_key))
    return {"id": rollout.id, "version": rollout.version, "status": rollout.status}


@router.get("/admin/flags/{flag_key}/rollouts")
async def list_rollouts(flag_key: str, container: Container = Depends(_admin)) -> list[dict]:
    return await _store(container).list_rollouts(flag_key)


@router.get("/admin/promotions")
async def list_promotions(
    status: Literal["pending", "approved", "rejected", "expired"] = "pending", container: Container = Depends(_admin)
) -> list[dict]:
    return await _store(container).list_requests(status)


@router.post("/admin/promotions/{request_id}/approve")
async def approve_promotion(request_id: int, container: Container = Depends(_admin)) -> dict:
    rollout = await _run(_governor(container).approve(request_id))
    return {"id": rollout.id, "percent": rollout.percent, "status": rollout.status}


@router.post("/admin/promotions/{request_id}/reject")
async def reject_promotion(request_id: int, container: Container = Depends(_admin)) -> dict:
    await _run(_governor(container).reject(request_id))
    return {"id": request_id, "status": "rejected"}


# ---------------------------------------------------------------- dashboard


@router.get("/admin/flags")
async def list_flags(container: Container = Depends(_admin)) -> list[str]:
    return await _store(container).known_flags()


@router.get("/admin/metrics-catalog")
async def metrics_catalog(container: Container = Depends(_admin)) -> dict[str, str]:
    return RULE_METRICS


@router.get("/admin/flags/{flag_key}/metrics")
async def variant_metrics(flag_key: str, hours: float = 24, container: Container = Depends(_admin)) -> dict:
    return await _store(container).variant_metrics(flag_key, hours)


@router.get("/admin/flags/{flag_key}/calls")
async def recent_calls(flag_key: str, failed: bool = False, limit: int = 20, container: Container = Depends(_admin)) -> list[dict]:
    return await _store(container).recent_calls(flag_key, failed_only=failed, limit=min(limit, 200))
