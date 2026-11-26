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
    flag = f"ps_it_{uuid.uuid4().hex[:8]}"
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
