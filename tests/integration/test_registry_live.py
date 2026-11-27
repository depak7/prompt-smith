"""Registry against the real Flagsmith Admin API (docker compose stack).

Needs FLAGSMITH_ADMIN_API_KEY and FLAGSMITH_CLIENT_KEY.
"""

from __future__ import annotations

import os
import uuid

import pytest

from promptsmith.adapters.control_plane.flagsmith import FlagsmithControlPlane
from promptsmith.core.models import PromptVariant
from promptsmith.core.registry import PromptRegistry

pytestmark = pytest.mark.integration

ADMIN_KEY = os.environ.get("FLAGSMITH_ADMIN_API_KEY")
ENV_KEY = os.environ.get("FLAGSMITH_CLIENT_KEY")


@pytest.fixture
async def registry():
    if not (ADMIN_KEY and ENV_KEY):
        pytest.skip("FLAGSMITH_ADMIN_API_KEY / FLAGSMITH_CLIENT_KEY not set")
    flag = f"agent_it_{uuid.uuid4().hex[:8]}"
    cp = FlagsmithControlPlane(api_url="http://localhost:8000/api/v1", admin_api_key=ADMIN_KEY,
                               project_id=1, environment_key=ENV_KEY)
    yield PromptRegistry(cp), flag
    if feature := await cp._feature(flag):
        await cp._call("DELETE", f"/projects/1/features/{feature['id']}/")
    await cp.aclose()


def as_map(states):
    return {s.variant.version: (s.variant.system_prompt, s.weight) for s in states}


async def test_full_lifecycle(registry):
    reg, flag = registry
    assert await reg.list(flag) == []
    await reg.save_version(flag, PromptVariant("v1", system_prompt="one", temperature=0.3))
    await reg.save_version(flag, PromptVariant("v2", system_prompt="two", max_tokens=60))
    await reg.save_version(flag, PromptVariant("v3", system_prompt="three"))
    assert as_map(await reg.list(flag)) == {"v1": ("one", 100.0), "v2": ("two", 0.0), "v3": ("three", 0.0)}

    await reg.set_weights(flag, {"v1": 20, "v2": 50, "v3": 30})
    assert as_map(await reg.list(flag)) == {"v1": ("one", 20.0), "v2": ("two", 50.0), "v3": ("three", 30.0)}

    # overwrite in place: both the control variant and a multivariate option
    await reg.save_version(flag, PromptVariant("v1", system_prompt="one, edited"))
    await reg.save_version(flag, PromptVariant("v2", system_prompt="two, edited"))
    states = {s.variant.version: s for s in await reg.list(flag)}
    assert as_map(states.values()) == {"v1": ("one, edited", 20.0), "v2": ("two, edited", 50.0), "v3": ("three", 30.0)}
    assert states["v2"].variant.max_tokens is None  # overwrite replaces the whole version


async def test_label_rules_and_version_keys(registry):
    import collections

    from promptsmith.adapters.flags.flagsmith import flagsmith_evaluator
    from promptsmith.core.models import CallContext

    reg, flag = registry
    await reg.save_version(flag, PromptVariant("base", system_prompt="base"))
    candidate = PromptVariant("cand", system_prompt="candidate")
    await reg.save_version(flag, candidate)
    await reg.set_weights(flag, {"base": 50, "cand": 50})
    cp = reg.control_plane
    await cp.set_label_override(flag, "vip", candidate)
    await cp.set_label_override(flag, "vip", candidate)  # idempotent
    await cp.set_label_override(flag, "staff", PromptVariant("base", system_prompt="base"))
    assert await cp.get_label_overrides(flag) == {"vip": "cand", "staff": "base"}
    ev = flagsmith_evaluator(environment_key=os.environ["PROMPTSMITH_FLAGSMITH_ENVIRONMENT_KEY"],
                             api_url="http://localhost:8000/api/v1/", fallback_for=lambda name: None)
    try:
        def served(label):
            return collections.Counter(ev.evaluate(flag, CallContext(call_id=f"c{i}", user_id=f"u{i}", label=label), {}).value["version"]
                                       for i in range(200))
        assert served("vip") == {"cand": 200} and served("staff") == {"base": 200}
        everyone = served(None)
        assert set(everyone) == {"base", "cand"} and 70 < everyone["cand"] < 130  # ~50/50 split by caller
        # the same caller always lands on the same version, call after call
        assert len({ev.evaluate(flag, CallContext(call_id=f"call-{n}", user_id="u7"), {}).value["version"] for n in range(20)}) == 1
        await cp.set_label_override(flag, "vip", None)
        await cp.set_label_override(flag, "never_created", None)  # removing a missing rule is a no-op
        assert await cp.get_label_overrides(flag) == {"staff": "base"}
        await cp.set_label_override(flag, "staff", None)
    finally:
        ev.close()


async def test_agents_are_listed_with_descriptions(registry):
    reg, flag = registry
    agent_id = flag.removeprefix("agent_")
    await reg.create_agent(agent_id, "Books appointments", PromptVariant("v1", system_prompt="one"))
    listed = {a.key: a.description for a in await reg.list_agents()}
    assert listed[flag] == "Books appointments"
    assert all(key.startswith("agent_") for key in listed)
    await reg.control_plane.set_description(flag, "Books and moves appointments")
    assert {a.key: a.description for a in await reg.list_agents()}[flag] == "Books and moves appointments"
