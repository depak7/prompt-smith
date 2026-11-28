"""Postgres-backed CallStore + TurnRecorder + EvalStore + RolloutStore (asyncpg).

- ``pin``: one upsert per call on its first turn (later turns hit the in-process cache).
- ``record``: never blocks the call; turns are queued and written in batches.
- Idle calls are ended by a sweeper; every replica runs it, the UPDATE is idempotent.
"""

from __future__ import annotations

import asyncio
import contextlib
import json
import logging
from collections.abc import AsyncIterator, Sequence
from datetime import UTC, datetime
from importlib.resources import files

import asyncpg

from promptsmith.core.evaluation import Criterion, EndedCall, EvalConfig, Evaluation, Threshold, TurnData
from promptsmith.core.governance import PromotionRequest, Rollout, RolloutPolicy
from promptsmith.core.models import CallContext, PromptVariant, TurnRecord

log = logging.getLogger(__name__)

_MIGRATION_LOCK = 7_239_001  # pg_advisory_lock key: one replica migrates at a time
_BATCH = 500


async def migrate(dsn: str) -> list[str]:
    """Apply pending ``migrations/*.sql`` in name order. Returns the names applied."""
    conn = await asyncpg.connect(dsn)
    try:
        await conn.execute("SELECT pg_advisory_lock($1)", _MIGRATION_LOCK)
        await conn.execute(
            "CREATE TABLE IF NOT EXISTS schema_migrations (name text PRIMARY KEY, applied_at timestamptz NOT NULL DEFAULT now())"
        )
        done = {r["name"] for r in await conn.fetch("SELECT name FROM schema_migrations")}
        applied = []
        for script in sorted(files("promptsmith.adapters.store").joinpath("migrations").iterdir(), key=lambda p: p.name):
            if script.name.endswith(".sql") and script.name not in done:
                async with conn.transaction():
                    await conn.execute(script.read_text())
                    await conn.execute("INSERT INTO schema_migrations (name) VALUES ($1)", script.name)
                applied.append(script.name)
        return applied
    finally:
        await conn.close()


class PostgresStore:
    def __init__(self, dsn: str, *, queue_size: int = 10_000):
        self._dsn = dsn
        self._pool: asyncpg.Pool | None = None
        self._queue: asyncio.Queue[tuple] = asyncio.Queue(maxsize=queue_size)
        self._writer: asyncio.Task | None = None
        self._sweeper: asyncio.Task | None = None
        self.dropped_turns = 0

    async def start(self, idle_timeout_s: float, sweep_every_s: float = 15) -> None:
        self._pool = await asyncpg.create_pool(self._dsn, min_size=2, max_size=10, command_timeout=5)
        self._writer = asyncio.create_task(self._write_loop())
        self._sweeper = asyncio.create_task(self._sweep_loop(idle_timeout_s, sweep_every_s))

    async def aclose(self) -> None:
        if self._sweeper:
            self._sweeper.cancel()
        if self._writer:
            await self._queue.join()  # flush what's queued
            self._writer.cancel()
        if self._pool:
            await self._pool.close()

    # ------------------------------------------------------------- CallStore

    async def pin(self, context: CallContext, flag_key: str, variant: PromptVariant) -> PromptVariant:
        row = await self._pool.fetchrow(
            """
            INSERT INTO calls (call_id, agent_id, user_id, label, flag_key, variant)
            VALUES ($1, $2, $3, $4, $5, $6::jsonb)
            ON CONFLICT (call_id) DO UPDATE SET last_turn_at = now()
            RETURNING variant
            """,
            context.call_id, context.agent_id, context.user_id, context.label, flag_key,
            json.dumps(variant.to_payload()),
        )
        return PromptVariant.from_payload(json.loads(row["variant"]))

    async def end_call(self, call_id: str) -> bool:
        result = await self._pool.execute(
            """
            UPDATE calls SET ended_at = now(), end_reason = 'explicit'
            WHERE call_id = $1 AND (ended_at IS NULL OR end_reason = 'idle')
            """,
            call_id,
        )
        if result == "UPDATE 0":
            return await self._pool.fetchval("SELECT true FROM calls WHERE call_id = $1", call_id) or False
        return True

    async def end_idle_calls(self, idle_seconds: float) -> int:
        result = await self._pool.execute(
            """
            UPDATE calls SET ended_at = now(), end_reason = 'idle'
            WHERE ended_at IS NULL AND last_turn_at < now() - make_interval(secs => $1)
            """,
            idle_seconds,
        )
        return int(result.split()[-1])

    # ---------------------------------------------------------- TurnRecorder

    def record(self, turn: TurnRecord) -> None:
        res = turn.resolution
        row = (
            turn.context.call_id, datetime.now(UTC), res.variant.version, res.reason, res.eval_us, turn.model,
            turn.stream, turn.status, turn.ttft_ms, turn.total_ms, turn.user_text, turn.response_text,
            turn.finish_reason, turn.error or res.error,
        )
        try:
            self._queue.put_nowait(row)
        except asyncio.QueueFull:  # database is down or too slow: drop rather than slow the call
            self.dropped_turns += 1
            if self.dropped_turns % 1000 == 1:
                log.error("turn queue full; dropped %d turns so far", self.dropped_turns)

    async def _write_loop(self) -> None:
        while True:
            batch = [await self._queue.get()]
            while len(batch) < _BATCH and not self._queue.empty():
                batch.append(self._queue.get_nowait())
            try:
                await self._write(batch)
            except Exception:
                log.exception("failed to write %d turns; dropped", len(batch))
            finally:
                for _ in batch:
                    self._queue.task_done()

    async def _write(self, rows: list[tuple]) -> None:
        call_ids = list({r[0] for r in rows if r[0] is not None})
        async with self._pool.acquire() as conn, conn.transaction():
            await conn.executemany(
                """
                INSERT INTO turns (call_id, created_at, variant_version, flag_reason, eval_us, model, stream,
                                   status, ttft_ms, total_ms, user_text, response_text, finish_reason, error)
                VALUES ($1, $2, $3, $4, $5, $6, $7, $8, $9, $10, $11, $12, $13, $14)
                """,
                rows,
            )
            if call_ids:
                # A turn after an idle end means the caller was only quiet: reopen the
                # call, and drop any evaluation so it is re-evaluated when it ends again.
                await conn.execute(
                    """
                    UPDATE calls SET last_turn_at = now(),
                        ended_at = CASE WHEN end_reason = 'idle' THEN NULL ELSE ended_at END,
                        evaluated_at = CASE WHEN end_reason = 'idle' THEN NULL ELSE evaluated_at END,
                        eval_claimed_at = CASE WHEN end_reason = 'idle' THEN NULL ELSE eval_claimed_at END,
                        end_reason = CASE WHEN end_reason = 'idle' THEN NULL ELSE end_reason END
                    WHERE call_id = ANY($1)
                    """,
                    call_ids,
                )

    # ------------------------------------------------------------- EvalStore

    async def claim_ended_call(self, grace_s: float) -> EndedCall | None:
        # The grace period lets the batched writer land the call's last turns.
        # A claim older than 10 minutes is treated as a crashed worker and retried.
        row = await self._pool.fetchrow(
            """
            UPDATE calls SET eval_claimed_at = now()
            WHERE call_id = (
                SELECT call_id FROM calls
                WHERE ended_at IS NOT NULL AND evaluated_at IS NULL
                  AND ended_at < now() - make_interval(secs => $1)
                  AND (eval_claimed_at IS NULL OR eval_claimed_at < now() - interval '10 minutes')
                ORDER BY ended_at LIMIT 1
                FOR UPDATE SKIP LOCKED
            )
            RETURNING call_id, flag_key, variant, user_id
            """,
            grace_s,
        )
        if row is None:
            return None
        turns = await self._pool.fetch(
            """
            SELECT created_at, status, ttft_ms, total_ms, user_text, response_text, finish_reason, error
            FROM turns WHERE call_id = $1 ORDER BY id
            """,
            row["call_id"],
        )
        return EndedCall(
            row["call_id"], row["flag_key"], PromptVariant.from_payload(json.loads(row["variant"])),
            [TurnData(**dict(t)) for t in turns], row["user_id"],
        )

    async def get_eval_config(self, flag_key: str) -> EvalConfig:
        raw = await self._pool.fetchval("SELECT config FROM eval_configs WHERE flag_key = $1", flag_key)
        if raw is None:
            return EvalConfig()
        data = json.loads(raw)
        return EvalConfig(
            judge_sample_percent=data.get("judge_sample_percent", 100.0),
            criteria=tuple(Criterion(**c) for c in data.get("criteria", ())),
            thresholds=tuple(Threshold(**t) for t in data.get("thresholds", ())),
        )

    async def put_eval_config(self, flag_key: str, config: dict) -> None:
        await self._pool.execute(
            """
            INSERT INTO eval_configs (flag_key, config) VALUES ($1, $2::jsonb)
            ON CONFLICT (flag_key) DO UPDATE SET config = EXCLUDED.config, updated_at = now()
            """,
            flag_key, json.dumps(config),
        )

    async def save_evaluation(self, evaluation: Evaluation) -> None:
        async with self._pool.acquire() as conn, conn.transaction():
            await conn.execute("DELETE FROM call_metrics WHERE call_id = $1", evaluation.call_id)
            await conn.executemany(
                "INSERT INTO call_metrics (call_id, name, value, passed, detail) VALUES ($1, $2, $3, $4, $5)",
                [(evaluation.call_id, m.name, m.value, m.passed, m.detail) for m in evaluation.metrics],
            )
            await conn.execute(
                """
                UPDATE calls SET evaluated_at = now(), passed = $2, judged = $3, judge_error = $4, failures = $5
                WHERE call_id = $1
                """,
                evaluation.call_id, evaluation.passed, evaluation.judged, evaluation.judge_error,
                list(evaluation.failures),
            )

    async def get_call(self, call_id: str) -> dict | None:
        call = await self._pool.fetchrow(
            """
            SELECT call_id, agent_id, user_id, label, flag_key, variant->>'version' AS variant, started_at,
                   ended_at, end_reason, evaluated_at, passed, judged, judge_error, failures
            FROM calls WHERE call_id = $1
            """,
            call_id,
        )
        if call is None:
            return None
        metrics = await self._pool.fetch(
            "SELECT name, value, passed, detail FROM call_metrics WHERE call_id = $1 ORDER BY name", call_id
        )
        turns = await self._pool.fetch(
            """
            SELECT created_at, variant_version, flag_reason, status, ttft_ms, total_ms, user_text, response_text,
                   finish_reason, error
            FROM turns WHERE call_id = $1 ORDER BY id
            """,
            call_id,
        )
        return {**dict(call), "metrics": [dict(m) for m in metrics], "turns": [dict(t) for t in turns]}

    # ---------------------------------------------------------- RolloutStore

    @contextlib.asynccontextmanager
    async def flag_lock(self, flag_key: str) -> AsyncIterator[None]:
        async with self._pool.acquire() as conn:
            await conn.execute("SELECT pg_advisory_lock(hashtext('promptsmith:flag:' || $1))", flag_key)
            try:
                yield
            finally:
                await conn.execute("SELECT pg_advisory_unlock(hashtext('promptsmith:flag:' || $1))", flag_key)

    async def get_policy(self, flag_key: str) -> RolloutPolicy:
        raw = await self._pool.fetchval("SELECT config->'rollout' FROM eval_configs WHERE flag_key = $1", flag_key)
        return RolloutPolicy(**json.loads(raw)) if raw else RolloutPolicy()

    @staticmethod
    def _rollout(row) -> Rollout:
        return Rollout(row["id"], row["flag_key"], row["version"], row["trusted"], tuple(row["steps"]), row["percent"],
                       row["status"], row["started_at"], row["step_started_at"])

    @staticmethod
    def _request(row) -> PromotionRequest:
        return PromotionRequest(row["id"], row["rollout_id"], row["flag_key"], row["version"], row["from_percent"],
                                row["to_percent"], row["pass_rate"], row["calls"], row["status"], row["created_at"])

    async def active_rollouts(self) -> list[Rollout]:
        return [self._rollout(r) for r in await self._pool.fetch("SELECT * FROM rollouts WHERE status = 'active'")]

    async def get_rollout(self, rollout_id: int) -> Rollout | None:
        row = await self._pool.fetchrow("SELECT * FROM rollouts WHERE id = $1", rollout_id)
        return self._rollout(row) if row else None

    async def active_rollout(self, flag_key: str) -> Rollout | None:
        row = await self._pool.fetchrow("SELECT * FROM rollouts WHERE flag_key = $1 AND status = 'active'", flag_key)
        return self._rollout(row) if row else None

    async def create_rollout(self, flag_key: str, version: str, trusted: str, steps: Sequence[float], percent: float) -> Rollout:
        row = await self._pool.fetchrow(
            """
            INSERT INTO rollouts (flag_key, version, trusted, steps, percent, status)
            VALUES ($1, $2, $3, $4, $5, 'active') RETURNING *
            """,
            flag_key, version, trusted, list(steps), percent,
        )
        return self._rollout(row)

    async def update_rollout(self, rollout: Rollout, *, reset_step_clock: bool = False) -> Rollout:
        row = await self._pool.fetchrow(
            """
            UPDATE rollouts SET percent = $2, status = $3, updated_at = now(),
                step_started_at = CASE WHEN $4 THEN now() ELSE step_started_at END
            WHERE id = $1 RETURNING *
            """,
            rollout.id, rollout.percent, rollout.status, reset_step_clock,
        )
        return self._rollout(row)

    async def recent_results(self, flag_key: str, version: str, since: datetime, limit: int) -> list[bool]:
        rows = await self._pool.fetch(
            """
            SELECT passed FROM calls
            WHERE flag_key = $1 AND variant->>'version' = $2 AND evaluated_at IS NOT NULL AND started_at >= $3
            ORDER BY evaluated_at DESC LIMIT $4
            """,
            flag_key, version, since, limit,
        )
        return [r["passed"] for r in rows]

    async def pending_request(self, rollout_id: int) -> PromotionRequest | None:
        row = await self._pool.fetchrow(
            "SELECT * FROM promotion_requests WHERE rollout_id = $1 AND status = 'pending'", rollout_id
        )
        return self._request(row) if row else None

    async def get_request(self, request_id: int) -> PromotionRequest | None:
        row = await self._pool.fetchrow("SELECT * FROM promotion_requests WHERE id = $1", request_id)
        return self._request(row) if row else None

    async def create_request(self, rollout: Rollout, to_percent: float, pass_rate: float, calls: int) -> PromotionRequest:
        row = await self._pool.fetchrow(
            """
            INSERT INTO promotion_requests (rollout_id, flag_key, version, from_percent, to_percent, pass_rate, calls, status)
            VALUES ($1, $2, $3, $4, $5, $6, $7, 'pending') RETURNING *
            """,
            rollout.id, rollout.flag_key, rollout.version, rollout.percent, to_percent, pass_rate, calls,
        )
        return self._request(row)

    async def set_request_status(self, request_id: int, status: str) -> None:
        await self._pool.execute(
            "UPDATE promotion_requests SET status = $2, decided_at = now() WHERE id = $1", request_id, status
        )

    async def add_event(self, rollout: Rollout, event: str, detail: dict) -> None:
        await self._pool.execute(
            "INSERT INTO rollout_events (rollout_id, flag_key, version, event, detail) VALUES ($1, $2, $3, $4, $5::jsonb)",
            rollout.id, rollout.flag_key, rollout.version, event, json.dumps(detail),
        )

    async def list_rollouts(self, flag_key: str) -> list[dict]:
        rollouts = await self._pool.fetch("SELECT * FROM rollouts WHERE flag_key = $1 ORDER BY id DESC LIMIT 20", flag_key)
        events = await self._pool.fetch(
            """
            SELECT rollout_id, event, detail, created_at FROM rollout_events
            WHERE rollout_id = ANY($1) ORDER BY id
            """,
            [r["id"] for r in rollouts],
        )
        out = []
        for r in rollouts:
            item = {k: r[k] for k in ("id", "version", "trusted", "steps", "percent", "status",
                                      "started_at", "step_started_at")}
            item["events"] = [{"event": e["event"], "detail": json.loads(e["detail"]), "at": e["created_at"]}
                              for e in events if e["rollout_id"] == r["id"]]
            out.append(item)
        return out

    async def list_requests(self, status: str) -> list[dict]:
        rows = await self._pool.fetch(
            "SELECT * FROM promotion_requests WHERE status = $1 ORDER BY id DESC LIMIT 100", status
        )
        return [dict(r) for r in rows]

    # ------------------------------------------------------------ dashboard

    async def variant_metrics(self, flag_key: str, hours: float) -> dict:
        """Per variant over the last ``hours``: call counts, pass rate, and each metric's
        average / p95 / pass rate across calls."""
        calls = await self._pool.fetch(
            """
            SELECT variant->>'version' AS variant, count(*) AS calls,
                   count(*) FILTER (WHERE evaluated_at IS NOT NULL) AS evaluated,
                   count(*) FILTER (WHERE judged) AS judged,
                   (avg(passed::int) FILTER (WHERE evaluated_at IS NOT NULL))::float8 AS pass_rate
            FROM calls WHERE flag_key = $1 AND started_at > now() - make_interval(hours => $2)
            GROUP BY 1
            """,
            flag_key, hours,
        )
        metrics = await self._pool.fetch(
            """
            SELECT c.variant->>'version' AS variant, m.name, avg(m.value) AS avg,
                   percentile_cont(0.95) WITHIN GROUP (ORDER BY m.value) AS p95,
                   avg(m.passed::int)::float8 AS pass_rate
            FROM call_metrics m JOIN calls c USING (call_id)
            WHERE c.flag_key = $1 AND c.started_at > now() - make_interval(hours => $2)
            GROUP BY 1, 2
            """,
            flag_key, hours,
        )
        out = {r["variant"]: {**{k: r[k] for k in ("calls", "evaluated", "judged", "pass_rate")}, "metrics": {}}
               for r in calls}
        for m in metrics:
            out[m["variant"]]["metrics"][m["name"]] = {"avg": m["avg"], "p95": m["p95"], "pass_rate": m["pass_rate"]}
        return out

    async def agent_stats(self, hours: float) -> dict[str, dict]:
        """Per flag over the last ``hours``: calls, evaluated calls, pass rate."""
        rows = await self._pool.fetch(
            """
            SELECT flag_key, count(*) AS calls,
                   count(*) FILTER (WHERE evaluated_at IS NOT NULL) AS evaluated,
                   (avg(passed::int) FILTER (WHERE evaluated_at IS NOT NULL))::float8 AS pass_rate
            FROM calls WHERE started_at > now() - make_interval(hours => $1)
            GROUP BY flag_key
            """,
            hours,
        )
        return {r["flag_key"]: {"calls": r["calls"], "evaluated": r["evaluated"], "pass_rate": r["pass_rate"]} for r in rows}

    async def check_pass_rates(self, flag_key: str, hours: float) -> dict[str, dict]:
        """Per quality check (metrics with a threshold, and AI reviewer questions)."""
        rows = await self._pool.fetch(
            """
            SELECT m.name, count(*) AS calls, avg(m.passed::int)::float8 AS pass_rate
            FROM call_metrics m JOIN calls c USING (call_id)
            WHERE c.flag_key = $1 AND c.started_at > now() - make_interval(hours => $2) AND m.passed IS NOT NULL
            GROUP BY m.name
            """,
            flag_key, hours,
        )
        return {r["name"]: {"calls": r["calls"], "pass_rate": r["pass_rate"]} for r in rows}

    async def recent_calls(self, flag_key: str, *, failed_only: bool, limit: int) -> list[dict]:
        rows = await self._pool.fetch(
            """
            SELECT call_id, variant->>'version' AS variant, agent_id, label, started_at, ended_at, passed, failures
            FROM calls
            WHERE flag_key = $1 AND evaluated_at IS NOT NULL AND (NOT $2 OR passed = false)
            ORDER BY evaluated_at DESC LIMIT $3
            """,
            flag_key, failed_only, limit,
        )
        return [dict(r) for r in rows]

    async def known_flags(self) -> list[str]:
        rows = await self._pool.fetch(
            "SELECT flag_key FROM eval_configs UNION SELECT DISTINCT flag_key FROM calls ORDER BY 1"
        )
        return [r["flag_key"] for r in rows]

    async def _sweep_loop(self, idle_timeout_s: float, every_s: float) -> None:
        while True:
            await asyncio.sleep(every_s)
            try:
                if ended := await self.end_idle_calls(idle_timeout_s):
                    log.info("ended %d idle calls", ended)
            except Exception:
                log.exception("idle-call sweep failed")
