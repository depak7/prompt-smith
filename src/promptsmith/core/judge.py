"""LLM-as-a-judge over any LLMClient: one request per call, Yes/No per criterion."""

from __future__ import annotations

import json
import re
from collections.abc import Sequence

from promptsmith.core.evaluation import Criterion, EndedCall
from promptsmith.core.ports import LLMClient

_SYSTEM = """You review phone calls between a voice agent and a caller.
You get the agent's instructions, the transcript, and numbered criteria.
Answer every criterion with "yes" or "no" and a one-sentence reason.
Reply with JSON only, no other text, in exactly this shape:
{"<criterion key>": {"answer": "yes" | "no", "reason": "<one sentence>"}, ...}"""


def transcript(call: EndedCall) -> str:
    lines = []
    for turn in call.turns:
        if turn.user_text:
            lines.append(f"Caller: {turn.user_text}")
        if turn.status >= 400:
            lines.append("Agent: [no reply: the LLM request failed]")
        else:
            reply = turn.response_text or "[tool call]"
            lines.append(f"Agent: {reply}" + (" [cut off]" if turn.error else ""))
    return "\n".join(lines)


def _parse(content: str, criteria: Sequence[Criterion]) -> dict[str, tuple[bool, str]]:
    match = re.search(r"\{.*\}", content, re.DOTALL)  # tolerate code fences / chatter
    if not match:
        raise ValueError(f"judge reply is not JSON: {content[:200]!r}")
    data = json.loads(match.group(0))
    out = {}
    for c in criteria:
        item = data.get(c.key)
        answer = str((item or {}).get("answer", "")).strip().lower()
        if answer not in ("yes", "no"):
            raise ValueError(f"judge gave no yes/no answer for {c.key!r}")
        out[c.key] = (answer == "yes", str(item.get("reason", "")).strip())
    return out


class LLMJudge:
    def __init__(self, llm: LLMClient, model: str):
        self._llm, self._model = llm, model

    async def judge(self, call: EndedCall, criteria: Sequence[Criterion]) -> dict[str, tuple[bool, str]]:
        questions = "\n".join(f'- "{c.key}": {c.question}' for c in criteria)
        user = (
            f"Agent instructions:\n{call.variant.system_prompt or '(none)'}\n\n"
            f"Transcript:\n{transcript(call)}\n\nCriteria:\n{questions}"
        )
        resp = await self._llm.complete(
            {"model": self._model, "temperature": 0,
             "messages": [{"role": "system", "content": _SYSTEM}, {"role": "user", "content": user}]},
            None,
        )
        if resp.status >= 400:
            raise RuntimeError(f"judge LLM returned {resp.status}: {str(resp.body)[:200]}")
        return _parse(resp.body["choices"][0]["message"]["content"], criteria)
