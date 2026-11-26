"""TurnRecorder that emits one structured JSON log line per turn."""

from __future__ import annotations

import json
import logging

from promptsmith.core.models import TurnRecord

log = logging.getLogger("promptsmith.turns")


class LogRecorder:
    def record(self, turn: TurnRecord) -> None:
        ctx, res = turn.context, turn.resolution
        log.info(json.dumps({
            "event": "turn",
            "call_id": ctx.call_id,
            "user_id": ctx.user_id,
            "agent_id": ctx.agent_id,
            "cohort": ctx.cohort,
            "flag": res.flag_key,
            "variant": res.variant.version,
            "reason": res.reason,
            "eval_us": res.eval_us,
            "model": turn.model,
            "stream": turn.stream,
            "status": turn.status,
            "ttft_ms": turn.ttft_ms,
            "total_ms": turn.total_ms,
            "output_chars": len(turn.response_text),
            "finish_reason": turn.finish_reason,
            "error": turn.error or res.error,
        }, separators=(",", ":")))
