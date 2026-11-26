import contextlib
from dataclasses import replace
from datetime import UTC, datetime

import pytest

from promptsmith.core.governance import GENERAL, Governor, GovernanceError, PromotionRequest, Rollout, RolloutPolicy
from promptsmith.core.models import PromptVariant
from tests.test_registry import FakeControlPlane

POLICY = RolloutPolicy(stages=("internal", "beta_users"), rollback_min_calls=4, rollback_pass_rate=0.75,
                       promote_min_calls=5, promote_pass_rate=0.8)


class CohortControlPlane(FakeControlPlane):
    def __init__(self):
        super().__init__()
        self.overrides: dict[tuple[str, str], str] = {}

    async def set_cohort_override(self, flag_key, cohort, variant):
        if variant is None:
            self.overrides.pop((flag_key, cohort), None)
        else:
            self.overrides[(flag_key, cohort)] = variant.version


class MemoryRolloutStore:
    def __init__(self, policy=POLICY):
        self.policy, self.rollouts, self.requests, self.events = policy, {}, {}, []
        self.results: list[bool] = []  # evaluated calls of the candidate, newest last
        self.stage_clock_resets = 0

    @contextlib.asynccontextmanager
    async def flag_lock(self, flag_key):
        yield

    async def get_policy(self, flag_key):
        return self.policy

    async def active_rollouts(self):
        return [r for r in self.rollouts.values() if r.status == "active"]

    async def get_rollout(self, rollout_id):
        return self.rollouts.get(rollout_id)

    async def active_rollout(self, flag_key):
        return next((r for r in self.rollouts.values() if r.flag_key == flag_key and r.status == "active"), None)

    async def create_rollout(self, flag_key, version, baseline, stages):
        now = datetime.now(UTC)
        r = Rollout(len(self.rollouts) + 1, flag_key, version, baseline, tuple(stages), stages[0], 0.0, "active", now, now)
        self.rollouts[r.id] = r
        return r

    async def update_rollout(self, rollout, *, reset_stage_clock=False):
        if reset_stage_clock:
            self.stage_clock_resets += 1
            self.results = []  # new stage: evidence starts over (old calls predate the clock)
        self.rollouts[rollout.id] = rollout
        return rollout

    async def recent_results(self, flag_key, version, since, limit):
        return self.results[-limit:]

    async def pending_request(self, rollout_id):
        return next((q for q in self.requests.values() if q.rollout_id == rollout_id and q.status == "pending"), None)

    async def get_request(self, request_id):
        return self.requests.get(request_id)

    async def create_request(self, rollout, to_stage, pass_rate, calls):
        q = PromotionRequest(len(self.requests) + 1, rollout.id, rollout.flag_key, rollout.version, rollout.stage,
                             to_stage, pass_rate, calls, "pending", datetime.now(UTC))
        self.requests[q.id] = q
        return q

    async def set_request_status(self, request_id, status):
        self.requests[request_id] = replace(self.requests[request_id], status=status)

    async def add_event(self, rollout, event, detail):
        self.events.append((event, detail))


@pytest.fixture
async def setup():
    cp = CohortControlPlane()
    for version, weight in (("base", 100.0), ("cand", 0.0), ("other", 0.0)):
        await cp.upsert_variant("f", PromptVariant(version, system_prompt=version))
    store = MemoryRolloutStore()
    return Governor(store, cp), store, cp


def weights(cp):
    return {v: s.weight for v, s in cp.flags["f"].items()}


async def test_start_rollout_serves_first_cohort(setup):
    gov, store, cp = setup
    rollout = await gov.start_rollout("f", "cand")
    assert (rollout.stage, rollout.baseline) == ("internal", "base")
    assert cp.overrides == {("f", "internal"): "cand"}
    assert weights(cp) == {"base": 100, "cand": 0, "other": 0}
    with pytest.raises(GovernanceError, match="already active"):
        await gov.start_rollout("f", "other")


@pytest.mark.parametrize("version, error", [("nope", "unknown version"), ("base", "already serves")])
async def test_start_rollout_validation(setup, version, error):
    gov, _, _ = setup
    with pytest.raises(GovernanceError, match=error):
        await gov.start_rollout("f", version)


async def test_failing_candidate_is_rolled_back_to_baseline(setup):
    gov, store, cp = setup
    await gov.start_rollout("f", "cand")
    store.results = [True, False, False, True]  # 50% < 75% over 4 calls
    await gov.tick()
    rollout = store.rollouts[1]
    assert rollout.status == "rolled_back" and cp.overrides == {}
    assert store.events[-1] == ("rolled_back", {"pass_rate": 0.5, "calls": 4, "threshold": 0.75, "traffic_to": "base"})


async def test_not_enough_calls_means_no_decision(setup):
    gov, store, cp = setup
    await gov.start_rollout("f", "cand")
    store.results = [False, False, False]  # below rollback_min_calls
    await gov.tick()
    assert store.rollouts[1].status == "active" and not store.requests


async def test_full_promotion_path_with_human_approvals(setup):
    gov, store, cp = setup
    await gov.start_rollout("f", "cand")

    store.results = [True] * 5
    await gov.tick()
    await gov.tick()  # no duplicate request while one is pending
    [req] = store.requests.values()
    assert (req.from_stage, req.to_stage, req.pass_rate, req.calls) == ("internal", "beta_users", 1.0, 5)
    assert cp.overrides == {("f", "internal"): "cand"}  # nothing moves without approval

    await gov.approve(req.id)
    assert cp.overrides == {("f", "internal"): "cand", ("f", "beta_users"): "cand"}

    store.results = [True] * 5
    await gov.tick()
    req = await store.pending_request(1)
    assert req.to_stage == GENERAL
    with pytest.raises(GovernanceError, match="general_percent"):
        await gov.approve(req.id)
    rollout = await gov.approve(req.id, general_percent=25)
    assert (rollout.stage, rollout.general_percent) == (GENERAL, 25)
    assert weights(cp) == {"base": 75, "cand": 25, "other": 0}

    store.results = [True] * 5
    await gov.tick()
    rollout = await gov.approve((await store.pending_request(1)).id, general_percent=100)
    assert rollout.status == "completed" and weights(cp) == {"base": 0, "cand": 100, "other": 0}
    assert cp.overrides == {}  # no longer needed
    assert ("completed", {"new_baseline": "cand"}) in store.events
    # the next rollout treats the promoted variant as its baseline
    assert (await gov.start_rollout("f", "other")).baseline == "cand"


async def test_rollback_in_general_returns_traffic_to_baseline(setup):
    gov, store, cp = setup
    await gov.start_rollout("f", "cand")
    for _ in range(2):
        store.results = [True] * 5
        await gov.tick()
        req = await store.pending_request(1)
        await gov.approve(req.id, general_percent=40 if req.to_stage == GENERAL else None)
    store.results = [True] * 5
    await gov.tick()
    await gov.approve((await store.pending_request(1)).id, general_percent=40)
    assert weights(cp) == {"base": 60, "cand": 40, "other": 0}

    store.results = [False] * 4
    await gov.tick()
    assert weights(cp) == {"base": 100, "cand": 0, "other": 0} and cp.overrides == {}


async def test_percent_cannot_take_traffic_from_other_variants(setup):
    gov, store, cp = setup
    await cp.set_weights("f", {"base": 70, "cand": 0, "other": 30})
    await gov.start_rollout("f", "cand")
    rollout = replace(store.rollouts[1], stage="beta_users")
    store.rollouts[1] = rollout
    req = await store.create_request(rollout, GENERAL, 1.0, 5)
    with pytest.raises(GovernanceError, match="only 70% can move"):
        await gov.approve(req.id, general_percent=80)


async def test_reject_and_stale_requests(setup):
    gov, store, cp = setup
    await gov.start_rollout("f", "cand")
    store.results = [True] * 5
    await gov.tick()
    req = await store.pending_request(1)
    await gov.reject(req.id)
    assert store.requests[req.id].status == "rejected" and store.stage_clock_resets == 1
    with pytest.raises(GovernanceError, match="already rejected"):
        await gov.approve(req.id)

    store.results = [True] * 5
    await gov.tick()
    stale = await store.pending_request(1)
    store.rollouts[1] = replace(store.rollouts[1], status="rolled_back")
    with pytest.raises(GovernanceError, match="expired"):
        await gov.approve(stale.id)
    assert store.requests[stale.id].status == "expired"


async def test_rollback_expires_pending_request(setup):
    gov, store, cp = setup
    await gov.start_rollout("f", "cand")
    store.results = [True] * 5
    await gov.tick()
    store.results = [False] * 5
    await gov.tick()
    assert [q.status for q in store.requests.values()] == ["expired"]
