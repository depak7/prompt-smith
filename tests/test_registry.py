import httpx
import pytest

from promptsmith.app import create_app
from promptsmith.bootstrap import NoFlags, build_container
from promptsmith.config import Settings
from promptsmith.core.models import PromptVariant
from promptsmith.core.ports import FlagInfo, VariantState
from promptsmith.core.registry import PromptRegistry, RegistryError

V1 = PromptVariant("v1", system_prompt="one")
V2 = PromptVariant("v2", system_prompt="two", temperature=0.2)


class FakeControlPlane:
    """Mimics Flagsmith semantics: first version 100%, new versions 0%."""

    def __init__(self):
        self.flags: dict[str, dict[str, VariantState]] = {}
        self.descriptions: dict[str, str] = {}
        self.labels: dict[tuple[str, str], str] = {}

    async def get_variants(self, flag_key):
        return list(self.flags.get(flag_key, {}).values())

    async def upsert_variant(self, flag_key, variant):
        flag = self.flags.setdefault(flag_key, {})
        old = flag.get(variant.version)
        flag[variant.version] = VariantState(variant, old.weight if old else (100.0 if not flag else 0.0))

    async def set_weights(self, flag_key, weights):
        for version, weight in weights.items():
            self.flags[flag_key][version] = VariantState(self.flags[flag_key][version].variant, weight)

    async def set_label_override(self, flag_key, label, variant):
        if variant is None:
            self.labels.pop((flag_key, label), None)
        else:
            self.labels[(flag_key, label)] = variant.version

    async def get_label_overrides(self, flag_key):
        return {label: v for (f, label), v in self.labels.items() if f == flag_key}

    async def list_flags(self, prefix):
        return [FlagInfo(k, self.descriptions.get(k, "")) for k in sorted(self.flags) if k.startswith(prefix)]

    async def set_description(self, flag_key, description):
        self.descriptions[flag_key] = description

    async def aclose(self):
        pass


@pytest.fixture
async def registry():
    reg = PromptRegistry(FakeControlPlane())
    await reg.save_version("agent_billing", V1)
    await reg.save_version("agent_billing", V2)
    return reg


@pytest.mark.parametrize("bad, message", [
    ({"v1": 50, "v2": 50, "v9": 0}, "unknown versions"),
    ({"v1": 100}, "weights missing"),
    ({"v1": 60, "v2": 60}, "sum to 100"),
    ({"v1": 120, "v2": -20}, ">= 0"),
])
async def test_split_validation(registry, bad, message):
    with pytest.raises(RegistryError, match=message):
        await registry.set_weights("agent_billing", bad)


async def test_create_agent_and_labels(registry):
    await registry.create_agent("support", "Answers support calls", V1)
    assert [(a.key, a.description) for a in await registry.list_agents()] == [
        ("agent_billing", ""), ("agent_support", "Answers support calls")]
    with pytest.raises(RegistryError, match="already exists"):
        await registry.create_agent("support", "", V1)
    await registry.set_label("agent_billing", "vip", "v2")
    assert await registry.control_plane.get_label_overrides("agent_billing") == {"vip": "v2"}
    with pytest.raises(RegistryError, match="unknown version"):
        await registry.set_label("agent_billing", "vip", "v9")
    await registry.set_label("agent_billing", "vip", None)
    assert await registry.control_plane.get_label_overrides("agent_billing") == {}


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


async def test_sign_in_check(admin_client):
    assert (await admin_client.get("/admin/session")).status_code == 401
    assert (await admin_client.get("/admin/session", headers=AUTH)).json() == {"ok": True, "prompts": True, "calls": False}


async def test_agent_lifecycle(admin_client):
    r = await admin_client.post("/admin/agents", headers=AUTH, json={
        "id": "Front-Desk", "description": "Books appointments", "system_prompt": "You book appointments."})
    assert r.status_code == 201 and r.json() == {"id": "front-desk", "endpoint": "/agents/front-desk/v1"}

    agents = (await admin_client.get("/admin/agents", headers=AUTH)).json()
    assert [(a["id"], a["description"], a["health"]) for a in agents] == [
        ("billing", "", "idle"), ("front-desk", "Books appointments", "idle")]

    await admin_client.put("/admin/agents/front-desk/versions/v2-warm", headers=AUTH, json={"system_prompt": "Warmer."})
    assert (await admin_client.put("/admin/agents/front-desk/split", headers=AUTH, json={"v1": 80, "v2-warm": 20})).status_code == 200
    assert (await admin_client.put("/admin/agents/front-desk/labels/VIP", headers=AUTH, json={"version": "v2-warm"})).json() == {
        "label": "vip", "version": "v2-warm"}

    page = (await admin_client.get("/admin/agents/front-desk", headers=AUTH)).json()
    assert page["endpoint"] == "/agents/front-desk/v1" and page["description"] == "Books appointments"
    assert [(v["version"], v["share"]) for v in page["versions"]] == [("v1", 80), ("v2-warm", 20)]
    assert (page["trusted"], page["labels"], page["health"]) == ("v1", {"vip": "v2-warm"}, "idle")
    assert admin_client.evaluator.refreshed >= 4  # every change is served by this replica right away


@pytest.mark.parametrize("method, path, body, status, detail", [
    ("get", "/admin/agents/nobody", None, 404, "no agent"),
    ("get", "/admin/agents/bad%20id", None, 400, "invalid agent id"),
    ("put", "/admin/agents/billing/versions/bad name", {}, 400, "invalid version name"),
    ("put", "/admin/agents/billing/split", {"nope": 100}, 400, "unknown versions"),
    ("put", "/admin/agents/billing/labels/v%20i%20p", {"version": "v1"}, 400, "invalid label"),
    ("put", "/admin/agents/billing/versions/v1", {"temperature": 5}, 422, None),
    ("post", "/admin/agents", {"id": "billing"}, 400, "already exists"),
])
async def test_admin_api_rejects_bad_input(admin_client, method, path, body, status, detail):
    kwargs = {"headers": AUTH} | ({"json": body} if body is not None else {})
    r = await getattr(admin_client, method)(path, **kwargs)
    assert r.status_code == status, r.text
    if detail:
        assert detail in r.json()["detail"]


async def test_flag_system_down_returns_502(admin_client, registry):
    async def down(*a):
        raise RuntimeError("Flagsmith GET ... -> 503")

    registry.control_plane.get_variants = down
    assert (await admin_client.get("/admin/agents/billing", headers=AUTH)).status_code == 502


async def test_registry_disabled_returns_404(make_client):
    client = make_client(admin_api_key="adm")
    assert (await client.get("/admin/agents", headers=AUTH)).status_code == 404


async def test_admin_api_disabled_without_admin_key(registry):
    container = build_container(Settings(_env_file=None, flag_provider="none"), evaluator=NoFlags(), registry=registry)
    client = httpx.AsyncClient(transport=httpx.ASGITransport(app=create_app(container)), base_url="http://gw.test")
    # no key configured + no token must NOT be treated as a match
    assert (await client.get("/admin/agents")).status_code == 404
    assert (await client.get("/admin/agents", headers={"Authorization": "Bearer "})).status_code == 404
