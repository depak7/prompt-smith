import httpx
import pytest

from promptsmith.app import create_app
from promptsmith.bootstrap import NoFlags, build_container
from promptsmith.config import Settings
from promptsmith.core.models import PromptVariant
from promptsmith.core.ports import VariantState
from promptsmith.core.registry import PromptRegistry, RegistryError

V1 = PromptVariant("v1", system_prompt="one")
V2 = PromptVariant("v2", system_prompt="two", temperature=0.2)


class FakeControlPlane:
    """Mimics Flagsmith semantics: first variant 100%, new variants 0%."""

    def __init__(self):
        self.flags: dict[str, dict[str, VariantState]] = {}

    async def get_variants(self, flag_key):
        return list(self.flags.get(flag_key, {}).values())

    async def upsert_variant(self, flag_key, variant):
        flag = self.flags.setdefault(flag_key, {})
        old = flag.get(variant.version)
        flag[variant.version] = VariantState(variant, old.weight if old else (100.0 if not flag else 0.0))

    async def set_weights(self, flag_key, weights):
        for version, weight in weights.items():
            self.flags[flag_key][version] = VariantState(self.flags[flag_key][version].variant, weight)

    async def aclose(self):
        pass


@pytest.fixture
async def registry():
    reg = PromptRegistry(FakeControlPlane())
    await reg.save_version("ps_prompt", V1)
    await reg.save_version("ps_prompt", V2)
    return reg


@pytest.mark.parametrize("bad, message", [
    ({"v1": 50, "v2": 50, "v9": 0}, "unknown versions"),
    ({"v1": 100}, "weights missing"),
    ({"v1": 60, "v2": 60}, "sum to 100"),
    ({"v1": 120, "v2": -20}, ">= 0"),
])
async def test_weight_validation(registry, bad, message):
    with pytest.raises(RegistryError, match=message):
        await registry.set_weights("ps_prompt", bad)


# ------------------------------------------------------------------------ HTTP


@pytest.fixture
def admin_client(registry):
    class RefreshCounter(NoFlags):
        refreshed = 0

        def refresh(self):
            RefreshCounter.refreshed += 1

    evaluator = RefreshCounter()
    container = build_container(
        Settings(_env_file=None, flag_provider="none", admin_api_key="adm"), evaluator=evaluator, registry=registry,
    )
    client = httpx.AsyncClient(transport=httpx.ASGITransport(app=create_app(container)), base_url="http://gw.test")
    client.evaluator = evaluator
    return client


AUTH = {"Authorization": "Bearer adm"}


async def test_admin_api_flow(admin_client):
    r = await admin_client.put("/admin/flags/ps_prompt/versions/v2", json={"system_prompt": "two, edited", "max_tokens": 50}, headers=AUTH)
    assert r.status_code == 200 and r.json() == {"version": "v2", "system_prompt": "two, edited", "max_tokens": 50}
    assert (await admin_client.put("/admin/flags/ps_prompt/weights", json={"v1": 40, "v2": 60}, headers=AUTH)).status_code == 200
    listed = (await admin_client.get("/admin/flags/ps_prompt/versions", headers=AUTH)).json()
    assert listed == [
        {"version": "v1", "system_prompt": "one", "weight": 40},
        {"version": "v2", "system_prompt": "two, edited", "max_tokens": 50, "weight": 60},
    ]
    assert admin_client.evaluator.refreshed == 2  # each write is served by this replica immediately


async def test_admin_api_rejects_bad_input_and_auth(admin_client):
    assert (await admin_client.get("/admin/flags/ps_prompt/versions")).status_code == 401
    assert (await admin_client.get("/admin/flags/ps_prompt/versions", headers={"Authorization": "Bearer x"})).status_code == 401
    assert (await admin_client.put("/admin/flags/ps_prompt/versions/v1", json={"temperature": 5}, headers=AUTH)).status_code == 422
    r = await admin_client.put("/admin/flags/ps_prompt/weights", json={"nope": 100}, headers=AUTH)
    assert r.status_code == 400 and "unknown versions" in r.json()["detail"]


async def test_flag_system_down_returns_502(admin_client, registry):
    async def down(*a):
        raise RuntimeError("Flagsmith GET ... -> 503")

    registry.control_plane.get_variants = down
    r = await admin_client.get("/admin/flags/ps_prompt/versions", headers=AUTH)
    assert r.status_code == 502


async def test_registry_disabled_returns_404(make_client):
    assert (await make_client().get("/admin/flags/ps_prompt/versions")).status_code == 404


async def test_admin_api_disabled_without_admin_key(registry):
    container = build_container(Settings(_env_file=None, flag_provider="none"), evaluator=NoFlags(), registry=registry)
    client = httpx.AsyncClient(transport=httpx.ASGITransport(app=create_app(container)), base_url="http://gw.test")
    # no key configured + no token must NOT be treated as a match
    assert (await client.get("/admin/flags/ps_prompt/versions")).status_code == 404
    assert (await client.get("/admin/flags/ps_prompt/versions", headers={"Authorization": "Bearer "})).status_code == 404
