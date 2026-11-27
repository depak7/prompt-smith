"""Admin API behind the dashboard, organised around agents (Bearer PROMPTSMITH_ADMIN_API_KEY).

    GET    /admin/session                              is this admin key valid?
    GET    /admin/checks-catalog                       quality checks, in plain words
    GET    /admin/agents                               every agent with health (sidebar)
    POST   /admin/agents                               add an agent with its first prompt
    GET    /admin/agents/{agent}                       everything the agent's home page shows
    PATCH  /admin/agents/{agent}                       change the description
    PUT    /admin/agents/{agent}/versions/{version}    create or overwrite a prompt version
    PUT    /admin/agents/{agent}/split                 {"v1": 90, "v2": 10}: share of callers
    PUT    /admin/agents/{agent}/labels/{label}        {"version": "v2"}: labelled callers hear v2
    DELETE /admin/agents/{agent}/labels/{label}
    GET    /admin/agents/{agent}/checks                quality checks, AI reviewer, rollout rules
    PUT    /admin/agents/{agent}/checks
    POST   /admin/agents/{agent}/rollout               {"version": "v2"}: start a rollout
    POST   /admin/agents/{agent}/rollout/stop          callers go back to the trusted version
    GET    /admin/agents/{agent}/rollouts              rollout history with timeline
    GET    /admin/agents/{agent}/calls?failed=true     recent evaluated calls
    GET    /admin/calls/{call_id}                      one call: transcript, checks, verdict
    GET    /admin/approvals                            approvals waiting, across agents
    POST   /admin/approvals/{id}/approve               grow to the next step
    POST   /admin/approvals/{id}/not-yet
"""

from __future__ import annotations

import asyncio
import hmac
import logging
from dataclasses import asdict
from typing import TYPE_CHECKING, Literal

from fastapi import APIRouter, Depends, HTTPException, Request
from pydantic import BaseModel, Field, field_validator

from promptsmith.core.agents import agent_from_flag, check_version_name, flag_key, normalize_agent_id, normalize_label
from promptsmith.core.evaluation import RULE_METRICS
from promptsmith.core.governance import Governor, GovernanceError
from promptsmith.core.models import PromptVariant
from promptsmith.core.registry import PromptRegistry, RegistryError

if TYPE_CHECKING:
    from promptsmith.adapters.store.postgres import PostgresStore
    from promptsmith.bootstrap import Container

log = logging.getLogger(__name__)
router = APIRouter(prefix="/admin")

WINDOW_HOURS = 24  # "today" on the dashboard means the last 24 hours

# How each rule metric reads in the UI. good="low" means smaller is better.
CHECKS_CATALOG: dict[str, dict] = {
    "ttft_p95_ms": {"label": "Time to first word", "unit": "ms", "good": "low",
                    "help": "How long callers wait before the agent starts speaking, for 95% of its replies."},
    "ttft_p50_ms": {"label": "Typical time to first word", "unit": "ms", "good": "low",
                    "help": "How long callers usually wait before the agent starts speaking."},
    "ttft_max_ms": {"label": "Slowest first word", "unit": "ms", "good": "low",
                    "help": "The longest wait in the call before the agent started speaking."},
    "turn_p95_ms": {"label": "Time to finish a reply", "unit": "ms", "good": "low",
                    "help": "How long a full reply takes, for 95% of replies."},
    "error_turns": {"label": "Failed replies", "unit": "replies", "good": "low",
                    "help": "Replies that never came because the language model returned an error."},
    "interrupted_turns": {"label": "Replies cut off", "unit": "replies", "good": "low",
                          "help": "Replies that stopped midway, usually because the caller spoke over the agent."},
    "unspeakable_turns": {"label": "Replies with links, lists or emoji", "unit": "replies", "good": "low",
                          "help": "Text a voice can't say naturally, like markdown, URLs or emoji."},
    "max_reply_words": {"label": "Longest reply", "unit": "words", "good": "low",
                        "help": "Long replies make callers wait and lose track."},
    "avg_reply_words": {"label": "Average reply length", "unit": "words", "good": "low", "help": ""},
    "tool_call_turns": {"label": "Tool calls", "unit": "turns", "good": "low", "help": "Turns where the agent called a tool."},
    "turns": {"label": "Turns in the call", "unit": "turns", "good": "low", "help": ""},
    "duration_s": {"label": "Call length", "unit": "s", "good": "low", "help": ""},
}
assert set(CHECKS_CATALOG) == set(RULE_METRICS), "every rule metric needs a plain-language name"


# ------------------------------------------------------------------- bodies


class VersionBody(BaseModel):
    system_prompt: str | None = None
    model: str | None = None
    temperature: float | None = Field(default=None, ge=0, le=2)
    max_tokens: int | None = Field(default=None, gt=0)


class NewAgentBody(VersionBody):
    id: str
    description: str = Field(default="", max_length=500)


class DescriptionBody(BaseModel):
    description: str = Field(max_length=500)


class LabelBody(BaseModel):
    version: str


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
            raise ValueError(f"unknown check; choose one of: {', '.join(RULE_METRICS)}")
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


class ChecksBody(BaseModel):
    judge_sample_percent: float = Field(default=100, ge=0, le=100)
    criteria: list[CriterionBody] = []
    thresholds: list[ThresholdBody] = []
    rollout: RolloutPolicyBody = RolloutPolicyBody()

    @field_validator("criteria")
    @classmethod
    def _unique(cls, criteria: list[CriterionBody]) -> list[CriterionBody]:
        if len({c.key for c in criteria}) != len(criteria):
            raise ValueError("AI reviewer questions need unique keys")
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
        raise HTTPException(401, "invalid admin key")
    return container


def _registry(container: Container) -> PromptRegistry:
    if container.registry is None:
        raise HTTPException(404, "prompt management is not enabled (PROMPTSMITH_CONTROL_PLANE=none)")
    return container.registry


def _store(container: Container) -> PostgresStore:
    if container.store is None:
        raise HTTPException(404, "call tracking is not enabled (PROMPTSMITH_DATABASE_URL not set)")
    return container.store


def _governor(container: Container) -> Governor:
    if container.governor is None:
        raise HTTPException(404, "rollouts need both PROMPTSMITH_DATABASE_URL and PROMPTSMITH_CONTROL_PLANE")
    return container.governor


def _flag(agent: str) -> str:
    try:
        return flag_key(normalize_agent_id(agent))
    except ValueError as exc:
        raise HTTPException(400, str(exc)) from exc


def _valid(fn, value: str) -> str:
    try:
        return fn(value)
    except ValueError as exc:
        raise HTTPException(400, str(exc)) from exc


async def _run(call):
    try:
        return await call
    except (RegistryError, GovernanceError) as exc:
        raise HTTPException(400, str(exc)) from exc
    except (RuntimeError, LookupError) as exc:  # flag system rejected or unreachable
        log.exception("flag system call failed")
        raise HTTPException(502, str(exc)) from exc


async def _apply(container: Container) -> None:
    """Serve the change from this replica now; other replicas pick it up on their next poll."""
    await asyncio.to_thread(container.evaluator.refresh)


def health(pass_rate: float | None) -> str:
    if pass_rate is None:
        return "idle"
    return "ok" if pass_rate >= 0.9 else "warn" if pass_rate >= 0.75 else "bad"


async def _existing_versions(container: Container, key: str) -> list:
    versions = await _run(_registry(container).list(key))
    if not versions:
        raise HTTPException(404, f"no agent {agent_from_flag(key)!r}")
    return versions


# ---------------------------------------------------------------- session


@router.get("/session")
async def session(container: Container = Depends(_admin)) -> dict:
    return {"ok": True, "prompts": container.registry is not None, "calls": container.store is not None}


@router.get("/checks-catalog")
async def checks_catalog(container: Container = Depends(_admin)) -> dict:
    return CHECKS_CATALOG


# ----------------------------------------------------------------- agents


@router.get("/agents")
async def list_agents(container: Container = Depends(_admin)) -> list[dict]:
    registry = _registry(container)
    agents = await _run(registry.list_agents())
    stats, pending, active = {}, [], {}
    if container.store:
        stats = await container.store.agent_stats(WINDOW_HOURS)
        pending = await container.store.list_requests("pending")
        active = {r.flag_key: r for r in await container.store.active_rollouts()}
    out = []
    for info in agents:
        versions = await registry.list(info.key)
        s = stats.get(info.key, {})
        rollout = active.get(info.key)
        out.append({
            "id": agent_from_flag(info.key),
            "description": info.description,
            "versions": [{"version": v.variant.version, "share": v.weight} for v in versions],
            "calls": s.get("calls", 0),
            "pass_rate": s.get("pass_rate"),
            "health": health(s.get("pass_rate")),
            "rollout": {"version": rollout.version, "percent": rollout.percent} if rollout else None,
            "approvals_waiting": sum(1 for r in pending if r["flag_key"] == info.key),
        })
    return out


@router.post("/agents", status_code=201)
async def create_agent(body: NewAgentBody, container: Container = Depends(_admin)) -> dict:
    agent_id = _valid(normalize_agent_id, body.id)
    first = PromptVariant(version="v1", system_prompt=body.system_prompt, model=body.model,
                          temperature=body.temperature, max_tokens=body.max_tokens)
    await _run(_registry(container).create_agent(agent_id, body.description, first))
    await _apply(container)
    return {"id": agent_id, "endpoint": f"/agents/{agent_id}/v1"}


@router.get("/agents/{agent}")
async def agent_overview(agent: str, container: Container = Depends(_admin)) -> dict:
    key = _flag(agent)
    registry = _registry(container)
    versions = await _existing_versions(container, key)
    labels = await _run(registry.control_plane.get_label_overrides(key))
    description = next((a.description for a in await _run(registry.list_agents()) if a.key == key), "")
    overview = {
        "id": agent_from_flag(key),
        "description": description,
        "endpoint": f"/agents/{agent_from_flag(key)}/v1",
        "versions": [{**v.variant.to_payload(), "share": v.weight} for v in versions],
        "trusted": max(versions, key=lambda v: v.weight).variant.version,
        "labels": labels,
        "window_hours": WINDOW_HOURS,
        "calls": 0, "pass_rate": None, "health": "idle",
        "checks": [], "version_stats": {}, "rollout": None, "approval": None, "problems": [],
    }
    store = container.store
    if store is None:
        return overview
    s = (await store.agent_stats(WINDOW_HOURS)).get(key, {})
    config = await store.get_eval_config(key)
    rates = await store.check_pass_rates(key, WINDOW_HOURS)
    checks = [{"kind": "automatic", "metric": t.metric, "op": t.op, "value": t.value,
               **CHECKS_CATALOG[t.metric], **rates.get(t.metric, {"calls": 0, "pass_rate": None})}
              for t in config.thresholds]
    checks += [{"kind": "ai_reviewer", "key": c.key, "label": c.question,
                **rates.get(f"judge.{c.key}", {"calls": 0, "pass_rate": None})} for c in config.criteria]
    rollouts = await store.list_rollouts(key)
    pending = [r for r in await store.list_requests("pending") if r["flag_key"] == key]
    variant_stats = await store.variant_metrics(key, WINDOW_HOURS)
    overview.update({
        "calls": s.get("calls", 0),
        "pass_rate": s.get("pass_rate"),
        "health": health(s.get("pass_rate")),
        "checks": checks,
        "version_stats": {v: {"calls": d["calls"], "pass_rate": d["pass_rate"]} for v, d in variant_stats.items()},
        "rollout": rollouts[0] if rollouts else None,
        "approval": pending[0] if pending else None,
        "problems": await store.recent_calls(key, failed_only=True, limit=5),
    })
    return overview


@router.patch("/agents/{agent}")
async def update_agent(agent: str, body: DescriptionBody, container: Container = Depends(_admin)) -> dict:
    key = _flag(agent)
    await _existing_versions(container, key)
    await _run(_registry(container).control_plane.set_description(key, body.description))
    return {"id": agent_from_flag(key), "description": body.description}


@router.put("/agents/{agent}/versions/{version}")
async def save_version(agent: str, version: str, body: VersionBody, container: Container = Depends(_admin)) -> dict:
    key = _flag(agent)
    await _existing_versions(container, key)
    variant = PromptVariant(version=_valid(check_version_name, version), **body.model_dump())
    await _run(_registry(container).save_version(key, variant))
    await _apply(container)
    return variant.to_payload()


@router.put("/agents/{agent}/split")
async def set_split(agent: str, shares: dict[str, float], container: Container = Depends(_admin)) -> dict:
    key = _flag(agent)
    await _existing_versions(container, key)
    if container.store and await container.store.active_rollout(key):
        raise HTTPException(409, "a rollout is managing this agent's split; stop it first")
    await _run(_registry(container).set_weights(key, shares))
    await _apply(container)
    return shares


@router.put("/agents/{agent}/labels/{label}")
async def set_label(agent: str, label: str, body: LabelBody, container: Container = Depends(_admin)) -> dict:
    key = _flag(agent)
    label = _valid(normalize_label, label)
    await _existing_versions(container, key)
    await _run(_registry(container).set_label(key, label, body.version))
    await _apply(container)
    return {"label": label, "version": body.version}


@router.delete("/agents/{agent}/labels/{label}")
async def remove_label(agent: str, label: str, container: Container = Depends(_admin)) -> dict:
    key = _flag(agent)
    label = _valid(normalize_label, label)
    await _run(_registry(container).set_label(key, label, None))
    await _apply(container)
    return {"label": label, "removed": True}


@router.get("/agents/{agent}/checks")
async def get_checks(agent: str, container: Container = Depends(_admin)) -> dict:
    key = _flag(agent)
    store = _store(container)
    config, policy = await store.get_eval_config(key), await store.get_policy(key)
    return ChecksBody(
        judge_sample_percent=config.judge_sample_percent,
        criteria=[CriterionBody(key=c.key, question=c.question) for c in config.criteria],
        thresholds=[ThresholdBody(metric=t.metric, op=t.op, value=t.value) for t in config.thresholds],
        rollout=RolloutPolicyBody(**{**asdict(policy), "steps": list(policy.steps)}),
    ).model_dump()


@router.put("/agents/{agent}/checks")
async def put_checks(agent: str, body: ChecksBody, container: Container = Depends(_admin)) -> dict:
    key = _flag(agent)
    if body.criteria and body.judge_sample_percent > 0 and not container.settings.judge_model:
        raise HTTPException(400, "AI reviewer questions need a reviewer model: set PROMPTSMITH_JUDGE_MODEL")
    await _store(container).put_eval_config(key, body.model_dump())
    return body.model_dump()


# --------------------------------------------------------------- rollouts


@router.post("/agents/{agent}/rollout")
async def start_rollout(agent: str, body: StartRolloutBody, container: Container = Depends(_admin)) -> dict:
    rollout = await _run(_governor(container).start_rollout(_flag(agent), body.version))
    return {"id": rollout.id, "version": rollout.version, "trusted": rollout.trusted, "percent": rollout.percent}


@router.post("/agents/{agent}/rollout/stop")
async def stop_rollout(agent: str, container: Container = Depends(_admin)) -> dict:
    rollout = await _run(_governor(container).stop(_flag(agent)))
    return {"id": rollout.id, "version": rollout.version, "status": rollout.status}


@router.get("/agents/{agent}/rollouts")
async def rollout_history(agent: str, container: Container = Depends(_admin)) -> list[dict]:
    return await _store(container).list_rollouts(_flag(agent))


@router.get("/approvals")
async def approvals(container: Container = Depends(_admin)) -> list[dict]:
    pending = await _store(container).list_requests("pending")
    return [{**r, "agent": agent_from_flag(r["flag_key"])} for r in pending]


@router.post("/approvals/{request_id}/approve")
async def approve(request_id: int, container: Container = Depends(_admin)) -> dict:
    rollout = await _run(_governor(container).approve(request_id))
    return {"id": rollout.id, "version": rollout.version, "percent": rollout.percent, "status": rollout.status}


@router.post("/approvals/{request_id}/not-yet")
async def not_yet(request_id: int, container: Container = Depends(_admin)) -> dict:
    await _run(_governor(container).reject(request_id))
    return {"id": request_id, "status": "rejected"}


# ------------------------------------------------------------------ calls


@router.get("/agents/{agent}/calls")
async def agent_calls(agent: str, failed: bool = False, limit: int = 30, container: Container = Depends(_admin)) -> list[dict]:
    return await _store(container).recent_calls(_flag(agent), failed_only=failed, limit=min(limit, 200))


@router.get("/calls/{call_id}")
async def get_call(call_id: str, container: Container = Depends(_admin)) -> dict:
    call = await _store(container).get_call(call_id)
    if call is None:
        raise HTTPException(404, f"unknown call {call_id!r}")
    return {**call, "agent": agent_from_flag(call["flag_key"])}
