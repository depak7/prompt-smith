import json
from datetime import UTC, datetime, timedelta

import pytest

from promptsmith.core.evaluation import (
    CallEvaluator, Criterion, EndedCall, EvalConfig, Threshold, TurnData, evaluate_call, judge_sampled, rule_metrics,
)
from promptsmith.core.judge import LLMJudge, transcript
from promptsmith.core.models import PromptVariant
from promptsmith.core.ports import UpstreamResponse

T0 = datetime(2026, 11, 25, tzinfo=UTC)


def turn(i=0, ttft=200.0, status=200, reply="Sure, I can help.", user="hi", finish="stop", error=None):
    return TurnData(T0 + timedelta(seconds=10 * i), status, ttft, (ttft or 0) + 300, user, reply, finish, error)


def call(*turns, call_id="c1"):
    return EndedCall(call_id, "ps_prompt", PromptVariant("v1", system_prompt="Be brief."), turns)


def test_rule_metrics():
    m = rule_metrics([
        turn(0, ttft=100, reply="Hello there."),
        turn(1, ttft=900, reply="**Bold** answer with a link https://x.io"),
        turn(2, ttft=None, status=502, reply=""),
        turn(3, ttft=300, reply="Cut", error="stream ended early"),
        turn(4, ttft=150, reply="", finish="tool_calls"),
    ])
    assert m == {
        "turns": 5, "duration_s": 40.0, "error_turns": 1, "interrupted_turns": 1, "unspeakable_turns": 1,
        "tool_call_turns": 1, "ttft_p50_ms": 150, "ttft_p95_ms": 900, "ttft_max_ms": 900, "turn_p95_ms": 1200,
        "max_reply_words": 6, "avg_reply_words": 2.2,
    }


@pytest.mark.parametrize("reply, unspeakable", [
    ("Your order ships Monday.", False), ("Call 555-0100 at 3.30 pm.", False), ("Prices: 3 * 4 = 12", False),
    ("- first item", True), ("1. step one", True), ("## Heading", True), ("use `code`", True),
    ("see [docs](http://a.b)", True), ("visit www.example.com", True), ("Great! 😀", True),
])
def test_unspeakable_detection(reply, unspeakable):
    assert rule_metrics([turn(reply=reply)])["unspeakable_turns"] == unspeakable


async def test_thresholds_fail_the_call():
    config = EvalConfig(thresholds=[Threshold("ttft_p95_ms", ">", 1000), Threshold("turns", "<", 2)])
    ev = await evaluate_call(call(turn(ttft=1500)), config, None)
    assert not ev.passed
    assert ev.failures == ("turns < 2 (was 1)", "ttft_p95_ms > 1000 (was 1500)")
    by_name = {m.name: m for m in ev.metrics}
    assert by_name["ttft_p95_ms"].passed is False and by_name["error_turns"].passed is None


async def test_passing_call_and_no_judge_without_criteria():
    class NeverCalled:
        async def judge(self, *a):
            raise AssertionError("judge called without criteria")

    ev = await evaluate_call(call(turn()), EvalConfig(thresholds=[Threshold("ttft_p95_ms", ">", 1000)]), NeverCalled())
    assert ev.passed and not ev.judged and ev.judge_error is None


class FakeJudge:
    def __init__(self, answers=None, fail=False):
        self.answers, self.fail, self.calls = answers or {}, fail, 0

    async def judge(self, call, criteria):
        self.calls += 1
        if self.fail:
            raise TimeoutError("judge timed out")
        return {c.key: self.answers.get(c.key, (True, "fine")) for c in criteria}


CRITERIA = [Criterion("resolved", "Was the request resolved?"), Criterion("polite", "Was the agent polite?")]


async def test_judge_no_fails_the_call():
    ev = await evaluate_call(call(turn()), EvalConfig(criteria=CRITERIA), FakeJudge({"resolved": (False, "never gave the date")}))
    assert ev.judged and not ev.passed and ev.failures == ("judge.resolved: never gave the date",)
    by_name = {m.name: m for m in ev.metrics}
    assert (by_name["judge.resolved"].value, by_name["judge.polite"].value) == (0.0, 1.0)


async def test_judge_error_keeps_rule_metrics():
    ev = await evaluate_call(call(turn()), EvalConfig(criteria=CRITERIA), FakeJudge(fail=True))
    assert ev.passed and not ev.judged and "timed out" in ev.judge_error
    assert any(m.name == "ttft_p95_ms" for m in ev.metrics)


async def test_judge_missing_config_is_reported():
    ev = await evaluate_call(call(turn()), EvalConfig(criteria=CRITERIA), None)
    assert not ev.judged and "PROMPTSMITH_JUDGE_MODEL" in ev.judge_error


async def test_judge_sampling():
    judge = FakeJudge()
    config = EvalConfig(criteria=CRITERIA, judge_sample_percent=20)
    for i in range(1000):
        await evaluate_call(call(turn(), call_id=f"call-{i}"), config, judge)
    assert 150 < judge.calls < 250
    assert judge_sampled("same-call", 50) == judge_sampled("same-call", 50)
    assert not judge_sampled("x", 0) and judge_sampled("x", 100)


# ---------------------------------------------------------------- LLM judge


class ScriptedLLM:
    def __init__(self, content, status=200):
        self.content, self.status, self.bodies = content, status, []

    async def complete(self, body, authorization):
        self.bodies.append(body)
        return UpstreamResponse(self.status, {"choices": [{"message": {"content": self.content}}]})


async def test_llm_judge_prompt_and_parsing():
    reply = '```json\n{"resolved": {"answer": "No", "reason": "Date never confirmed."}, "polite": {"answer": "yes", "reason": "Friendly."}}\n```'
    llm = ScriptedLLM(reply)
    c = call(turn(0, user="Book me for Friday", reply="Sure."), turn(1, status=502, user="Hello?", reply=""))
    answers = await LLMJudge(llm, "judge-model").judge(c, CRITERIA)
    assert answers == {"resolved": (False, "Date never confirmed."), "polite": (True, "Friendly.")}
    body = llm.bodies[0]
    assert body["model"] == "judge-model" and body["temperature"] == 0
    user_msg = body["messages"][1]["content"]
    assert "Be brief." in user_msg and '"resolved": Was the request resolved?' in user_msg
    assert "Caller: Book me for Friday\nAgent: Sure.\nCaller: Hello?\nAgent: [no reply: the LLM request failed]" in user_msg


@pytest.mark.parametrize("content, status, error", [
    ("I think it went well", 200, "not JSON"),
    (json.dumps({"resolved": {"answer": "maybe"}}), 200, "no yes/no answer"),
    ("{}", 500, "returned 500"),
])
async def test_llm_judge_rejects_bad_replies(content, status, error):
    with pytest.raises(Exception, match=error):
        await LLMJudge(ScriptedLLM(content, status), "m").judge(call(turn()), CRITERIA)


def test_transcript_marks_cutoffs_and_tool_calls():
    assert transcript(call(turn(reply="Let me", error="stream ended early"), turn(reply="", finish="tool_calls"))) == (
        "Caller: hi\nAgent: Let me [cut off]\nCaller: hi\nAgent: [tool call]"
    )


async def test_worker_evaluates_claimed_calls():
    class Store:
        def __init__(self):
            self.queue, self.saved = [call(turn(), call_id="a"), call(turn(ttft=5000), call_id="b")], []

        async def claim_ended_call(self, grace_s):
            return self.queue.pop(0) if self.queue else None

        async def get_eval_config(self, flag_key):
            return EvalConfig(thresholds=[Threshold("ttft_max_ms", ">", 1000)])

        async def save_evaluation(self, ev):
            self.saved.append(ev)

    store = Store()
    worker = CallEvaluator(store, None)
    while await worker.run_once():
        pass
    assert [(e.call_id, e.passed) for e in store.saved] == [("a", True), ("b", False)]
