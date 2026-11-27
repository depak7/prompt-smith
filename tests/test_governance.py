import contextlib
from dataclasses import replace
from datetime import UTC, datetime

import pytest

from promptsmith.core.governance import Governor, GovernanceError, PromotionRequest, Rollout, RolloutPolicy
from promptsmith.core.models import PromptVariant
from tests.test_registry import FakeControlPlane

POLICY = RolloutPolicy(steps=(5, 25, 50, 100), rollback_min_calls=4, rollback_pass_rate=0.75,
                       promote_min_calls=5, promote_pass_rate=0.8)


class LabelControlPlane(FakeControlPlane):
    def __init__(self):
        super().__init__()
        self.labels: dict[tuple[str, str], str] = {}

    async def set_label_override(self, flag_key, label, variant):
        if variant is None:
            self.labels.pop((flag_key, label), None)
        else:
            self.labels[(flag_key, label)] = variant.version

    async def get_label_overrides(self, flag_key):
        return {label: v for (f, label), v in self.labels.items() if f == flag_key}


class MemoryRolloutStore:
    def __init__(self, policy=POLICY):
        self.policy, self.rollouts, self.requests, self.events = policy, {}, {}, []
        self.results: list[bool] = []  # evaluated calls of the new version, newest last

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

    async def create_rollout(self, flag_key, version, trusted, steps, percent):
        now = datetime.now(UTC)
        r = Rollout(len(self.rollouts) + 1, flag_key, version, trusted, tuple(steps), percent, "active", now, now)
        self.rollouts[r.id] = r
        return r

    async def update_rollout(self, rollout, *, reset_step_clock=False):
        if reset_step_clock:
            self.results = []  # new step: evidence starts over (old calls predate the clock)
        self.rollouts[rollout.id] = rollout
        return rollout

    async def recent_results(self, flag_key, version, since, limit):
        return self.results[-limit:]

    async def pending_request(self, rollout_id):
        return next((q for q in self.requests.values() if q.rollout_id == rollout_id and q.status == "pending"), None)

    async def get_request(self, request_id):
        return self.requests.get(request_id)

    async def create_request(self, rollout, to_percent, pass_rate, calls):
        q = PromotionRequest(len(self.requests) + 1, rollout.id, rollout.flag_key, rollout.version, rollout.percent,
                             to_percent, pass_rate, calls, "pending", datetime.now(UTC))
        self.requests[q.id] = q
        return q

    async def set_request_status(self, request_id, status):
        self.requests[request_id] = replace(self.requests[request_id], status=status)

    async def add_event(self, rollout, event, detail):
        self.events.append((event, detail))


@pytest.fixture
async def setup():
    cp = LabelControlPlane()
    for version in ("v1", "v2", "v3"):
        await cp.upsert_variant("agent_billing", PromptVariant(version, system_prompt=version))
    store = MemoryRolloutStore()
    return Governor(store, cp), store, cp


def weights(cp):
    return {v: s.weight for v, s in cp.flags["agent_billing"].items()}


async def grow(gov, store):
    """Simulate a healthy step: enough passing calls, then a human approves."""
    store.results = [True] * 5
    await gov.tick()
    req = await store.pending_request(1)
    return await gov.approve(req.id)


async def test_start_gives_first_step_to_new_version(setup):
    gov, store, cp = setup
    rollout = await gov.start_rollout("agent_billing", "v2")
    assert (rollout.percent, rollout.trusted, rollout.next_percent()) == (5, "v1", 25)
    assert weights(cp) == {"v1": 95, "v2": 5, "v3": 0}
    assert store.events == [("started", {"percent": 5, "trusted": "v1"})]
    with pytest.raises(GovernanceError, match="already being rolled out"):
        await gov.start_rollout("agent_billing", "v3")


@pytest.mark.parametrize("version, error", [("nope", "unknown version"), ("v1", "already reaches 100%")])
async def test_start_rollout_validation(setup, version, error):
    gov, _, _ = setup
    with pytest.raises(GovernanceError, match=error):
        await gov.start_rollout("agent_billing", version)


async def test_full_path_needs_a_human_at_every_step(setup):
    gov, store, cp = setup
    await gov.start_rollout("agent_billing", "v2")
    store.results = [True] * 5
    await gov.tick()
    await gov.tick()  # no duplicate request while one is pending
    [req] = store.requests.values()
    assert (req.from_percent, req.to_percent, req.pass_rate, req.calls) == (5, 25, 1.0, 5)
    assert weights(cp)["v2"] == 5  # nothing grows without approval

    for expected in (25, 50):
        rollout = await gov.approve((await store.pending_request(1)).id)
        assert rollout.percent == expected and weights(cp) == {"v1": 100 - expected, "v2": expected, "v3": 0}
        store.results = [True] * 5
        await gov.tick()

    rollout = await gov.approve((await store.pending_request(1)).id)
    assert (rollout.percent, rollout.status) == (100, "completed")
    assert weights(cp) == {"v1": 0, "v2": 100, "v3": 0}
    assert ("completed", {"trusted": "v2"}) in store.events
    # the next rollout treats the finished version as the trusted one
    assert (await gov.start_rollout("agent_billing", "v3")).trusted == "v2"


async def test_failing_new_version_steps_back_automatically(setup):
    gov, store, cp = setup
    await gov.start_rollout("agent_billing", "v2")
    await grow(gov, store)  # now at 25%
    store.results = [True, False, False, True]  # 50% < 75% over 4 calls
    await gov.tick()
    rollout = store.rollouts[1]
    assert (rollout.status, rollout.percent) == ("rolled_back", 0)
    assert weights(cp) == {"v1": 100, "v2": 0, "v3": 0}
    assert store.events[-1] == ("stepped_back", {"pass_rate": 0.5, "calls": 4, "bar": 0.75, "callers_back_to": "v1"})


async def test_not_enough_calls_means_no_decision(setup):
    gov, store, cp = setup
    await gov.start_rollout("agent_billing", "v2")
    store.results = [False, False, False]  # fewer than rollback_min_calls
    await gov.tick()
    assert store.rollouts[1].status == "active" and not store.requests


async def test_human_can_stop_a_rollout(setup):
    gov, store, cp = setup
    await gov.start_rollout("agent_billing", "v2")
    await grow(gov, store)
    rollout = await gov.stop("agent_billing")
    assert rollout.status == "rolled_back" and weights(cp)["v1"] == 100
    assert store.events[-1] == ("stopped", {"callers_back_to": "v1"})
    with pytest.raises(GovernanceError, match="nothing is being rolled out"):
        await gov.stop("agent_billing")


async def test_share_cannot_come_from_other_versions(setup):
    gov, store, cp = setup
    await cp.set_weights("agent_billing", {"v1": 40, "v2": 0, "v3": 60})
    rollout = await gov.start_rollout("agent_billing", "v2")  # v3 has most callers, so it is the trusted one
    assert rollout.trusted == "v3" and weights(cp) == {"v1": 40, "v2": 5, "v3": 55}
    store.rollouts[1] = replace(rollout, percent=50)
    req = await store.create_request(store.rollouts[1], 100, 1.0, 5)
    with pytest.raises(GovernanceError, match="only 60% of callers can move"):
        await gov.approve(req.id)


async def test_not_yet_and_stale_requests(setup):
    gov, store, cp = setup
    await gov.start_rollout("agent_billing", "v2")
    store.results = [True] * 5
    await gov.tick()
    req = await store.pending_request(1)
    await gov.reject(req.id)
    assert store.requests[req.id].status == "rejected" and store.events[-1][0] == "not_yet"
    with pytest.raises(GovernanceError, match="already rejected"):
        await gov.approve(req.id)

    store.results = [True] * 5
    await gov.tick()
    stale = await store.pending_request(1)
    store.rollouts[1] = replace(store.rollouts[1], status="rolled_back")
    with pytest.raises(GovernanceError, match="expired"):
        await gov.approve(stale.id)
    assert store.requests[stale.id].status == "expired"


async def test_step_back_expires_pending_request(setup):
    gov, store, cp = setup
    await gov.start_rollout("agent_billing", "v2")
    store.results = [True] * 5
    await gov.tick()
    store.results = [False] * 5
    await gov.tick()
    assert [q.status for q in store.requests.values()] == ["expired"]
