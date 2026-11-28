"""Per-call evaluation: rule metrics (no LLM) + Yes/No judge criteria, checked
against the flag's thresholds. A call fails if any threshold is breached or any
judge criterion is answered "No"."""

from __future__ import annotations

import asyncio
import hashlib
import logging
import math
import operator
import re
from collections.abc import Callable, Sequence
from dataclasses import dataclass, field
from datetime import datetime
from typing import Protocol

from promptsmith.core.experiments import CALL_FAILED, CALL_PASSED, NoExperiments
from promptsmith.core.models import PromptVariant
from promptsmith.core.ports import ExperimentSink

log = logging.getLogger(__name__)

OPS: dict[str, Callable[[float, float], bool]] = {
    ">": operator.gt, ">=": operator.ge, "<": operator.lt, "<=": operator.le,
}

# Rule metrics computed for every ended call, from its turns.
RULE_METRICS = {
    "ttft_p50_ms": "median time to first token",
    "ttft_p95_ms": "95th percentile time to first token",
    "ttft_max_ms": "slowest time to first token",
    "turn_p95_ms": "95th percentile full turn time",
    "turns": "number of LLM turns",
    "duration_s": "first turn to last turn",
    "error_turns": "turns where the LLM request failed",
    "interrupted_turns": "replies cut off midway (caller barged in or stream broke)",
    "max_reply_words": "longest reply in words",
    "avg_reply_words": "average reply length in words",
    "unspeakable_turns": "replies containing markdown, URLs or emoji",
    "tool_call_turns": "turns that ended in a tool call",
}


@dataclass(frozen=True, slots=True)
class Threshold:
    """The call fails when ``metric op value`` is true, e.g. ttft_p95_ms > 1500."""

    metric: str
    op: str
    value: float

    def breached(self, observed: float) -> bool:
        return OPS[self.op](observed, self.value)

    def __str__(self) -> str:
        return f"{self.metric} {self.op} {self.value:g}"


@dataclass(frozen=True, slots=True)
class Criterion:
    key: str  # metric name becomes judge.<key>
    question: str  # Yes/No question; "No" fails the call


@dataclass(frozen=True, slots=True)
class EvalConfig:
    judge_sample_percent: float = 100.0
    criteria: Sequence[Criterion] = ()
    thresholds: Sequence[Threshold] = ()


@dataclass(frozen=True, slots=True)
class TurnData:
    created_at: datetime
    status: int
    ttft_ms: float | None
    total_ms: float | None
    user_text: str
    response_text: str
    finish_reason: str | None
    error: str | None


@dataclass(frozen=True, slots=True)
class EndedCall:
    call_id: str
    flag_key: str
    variant: PromptVariant
    turns: Sequence[TurnData]
    user_id: str | None = None  # the caller, when the bot sent one; experiments join on user_id or call_id


@dataclass(frozen=True, slots=True)
class MetricResult:
    name: str
    value: float
    passed: bool | None = None  # None: no threshold / not a pass-fail metric
    detail: str | None = None


@dataclass(frozen=True, slots=True)
class Evaluation:
    call_id: str
    metrics: Sequence[MetricResult]
    passed: bool
    judged: bool
    judge_error: str | None = None
    failures: Sequence[str] = field(default_factory=tuple)


class EvalStore(Protocol):
    async def claim_ended_call(self, grace_s: float) -> EndedCall | None:
        """Take one ended, not-yet-evaluated call; safe with many workers/replicas."""
        ...

    async def get_eval_config(self, flag_key: str) -> EvalConfig: ...

    async def save_evaluation(self, evaluation: Evaluation) -> None: ...


class Judge(Protocol):
    async def judge(self, call: EndedCall, criteria: Sequence[Criterion]) -> dict[str, tuple[bool, str]]:
        """Answer every criterion: key -> (yes?, one-line reason)."""
        ...


# ---------------------------------------------------------------- rule metrics

_UNSPEAKABLE = re.compile(
    r"\*\*|__|`|^\s{0,3}#{1,6}\s|^\s*[-*+]\s|^\s*\d+\.\s|\[[^\]]+\]\([^)]+\)"  # markdown
    r"|https?://|www\."  # URLs
    r"|[\U0001F300-\U0001FAFF☀-➿]",  # emoji
    re.MULTILINE,
)


def _percentile(values: Sequence[float], pct: float) -> float:
    ordered = sorted(values)
    return ordered[max(0, math.ceil(pct / 100 * len(ordered)) - 1)]  # nearest rank


def rule_metrics(turns: Sequence[TurnData]) -> dict[str, float]:
    ttfts = [t.ttft_ms for t in turns if t.ttft_ms is not None]
    totals = [t.total_ms for t in turns if t.total_ms is not None]
    ok = [t for t in turns if t.status < 400]
    words = [len(t.response_text.split()) for t in ok]
    out: dict[str, float] = {
        "turns": len(turns),
        "duration_s": (turns[-1].created_at - turns[0].created_at).total_seconds() if turns else 0.0,
        "error_turns": sum(t.status >= 400 for t in turns),
        "interrupted_turns": sum(t.status < 400 and t.error is not None for t in turns),
        "unspeakable_turns": sum(bool(_UNSPEAKABLE.search(t.response_text)) for t in ok),
        "tool_call_turns": sum(t.finish_reason == "tool_calls" for t in turns),
    }
    if ttfts:
        out |= {"ttft_p50_ms": _percentile(ttfts, 50), "ttft_p95_ms": _percentile(ttfts, 95), "ttft_max_ms": max(ttfts)}
    if totals:
        out["turn_p95_ms"] = _percentile(totals, 95)
    if words:
        out |= {"max_reply_words": max(words), "avg_reply_words": round(sum(words) / len(words), 1)}
    return out


def judge_sampled(call_id: str, percent: float) -> bool:
    """Deterministic per call: the same call always gets the same decision."""
    bucket = int.from_bytes(hashlib.sha256(call_id.encode()).digest()[:4], "big") % 10_000
    return bucket < percent * 100


# ------------------------------------------------------------------ evaluation


async def evaluate_call(call: EndedCall, config: EvalConfig, judge: Judge | None) -> Evaluation:
    values = rule_metrics(call.turns)
    by_metric = {t.metric: t for t in config.thresholds}
    results: list[MetricResult] = []
    failures: list[str] = []
    for name, value in values.items():
        threshold = by_metric.get(name)
        passed = None if threshold is None else not threshold.breached(value)
        if passed is False:
            failures.append(f"{threshold} (was {value:g})")
        results.append(MetricResult(name, value, passed))

    judged, judge_error = False, None
    if config.criteria and judge_sampled(call.call_id, config.judge_sample_percent):
        if judge is None:
            judge_error = "judge not configured (set PROMPTSMITH_JUDGE_MODEL)"
        else:
            try:
                answers = await judge.judge(call, config.criteria)
                for c in config.criteria:
                    yes, reason = answers[c.key]
                    results.append(MetricResult(f"judge.{c.key}", 1.0 if yes else 0.0, yes, reason))
                    if not yes:
                        failures.append(f"judge.{c.key}: {reason}")
                judged = True
            except Exception as exc:  # a broken judge must not hide the rule metrics
                judge_error = f"{type(exc).__name__}: {exc}"
                log.warning("judge failed for call %s: %s", call.call_id, judge_error)

    return Evaluation(call.call_id, results, not failures, judged, judge_error, tuple(failures))


class CallEvaluator:
    """Background workers: evaluate calls as they end. Every replica can run them."""

    def __init__(
        self, store: EvalStore, judge: Judge | None, *, workers: int = 4, grace_s: float = 5, idle_sleep_s: float = 2,
        experiments: ExperimentSink | None = None,
    ):
        self._store, self._judge = store, judge
        self._workers, self._grace, self._sleep = workers, grace_s, idle_sleep_s
        self._experiments = experiments or NoExperiments()
        self._tasks: list[asyncio.Task] = []

    def start(self) -> None:
        self._tasks = [asyncio.create_task(self._loop()) for _ in range(self._workers)]

    def stop(self) -> None:
        for task in self._tasks:
            task.cancel()

    async def run_once(self) -> Evaluation | None:
        call = await self._store.claim_ended_call(self._grace)
        if call is None:
            return None
        evaluation = await evaluate_call(call, await self._store.get_eval_config(call.flag_key), self._judge)
        await self._store.save_evaluation(evaluation)
        # Same identity as the exposure (targeting key: caller, else call), so the flag system can join them.
        self._experiments.convert(
            CALL_PASSED if evaluation.passed else CALL_FAILED,
            call.user_id or call.call_id,
            metadata={"flag": call.flag_key, "version": call.variant.version, "call_id": call.call_id},
        )
        return evaluation

    async def _loop(self) -> None:
        while True:
            try:
                if await self.run_once() is None:
                    await asyncio.sleep(self._sleep)
            except asyncio.CancelledError:
                raise
            except Exception:
                log.exception("call evaluation failed")
                await asyncio.sleep(self._sleep)
