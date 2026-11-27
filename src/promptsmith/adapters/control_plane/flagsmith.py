"""RolloutControlPlane over the Flagsmith Admin API.

A prompt flag is a Flagsmith MULTIVARIATE feature whose values are variant JSON
payloads. Flagsmith's model: the environment value is the "control" variant and
gets whatever traffic the other (multivariate) options don't. Each option's
``key`` is the version name, so Flagsmith reports which version a caller got.
A label rule is a segment (trait ``label`` equals the label) with its own value.
"""

from __future__ import annotations

import json
import math
from collections.abc import Mapping
from typing import Any

import httpx

from promptsmith.core.models import PromptVariant
from promptsmith.core.ports import FlagInfo, VariantState


_LABEL_SEGMENT = "ps_label_"


class FlagsmithControlPlane:
    def __init__(
        self,
        *,
        api_url: str,
        admin_api_key: str,
        project_id: int,
        environment_key: str,  # the environment's client-side key (not ser.…)
        transport: httpx.AsyncBaseTransport | None = None,
    ):
        self._project = project_id
        self._env = environment_key
        self._env_id: int | None = None
        self._http = httpx.AsyncClient(
            base_url=api_url.rstrip("/"),
            headers={"Authorization": f"Api-Key {admin_api_key}"},
            timeout=10.0,
            transport=transport,
        )

    # ------------------------------------------------------------ http helpers

    async def _call(self, method: str, path: str, **kwargs: Any) -> Any:
        resp = await self._http.request(method, path, **kwargs)
        if resp.status_code >= 400:
            raise RuntimeError(f"Flagsmith {method} {path} -> {resp.status_code}: {resp.text[:300]}")
        return resp.json() if resp.content else None

    async def _feature(self, flag_key: str) -> dict | None:
        page = await self._call("GET", f"/projects/{self._project}/features/", params={"search": flag_key})
        return next((f for f in page["results"] if f["name"] == flag_key), None)

    async def _env_state(self, feature_id: int) -> dict:
        page = await self._call("GET", f"/environments/{self._env}/featurestates/", params={"feature": feature_id})
        # the environment default, not a segment or identity override
        return next(s for s in page["results"] if s.get("feature_segment") is None and s.get("identity") is None)

    async def _environment_id(self) -> int:
        if self._env_id is None:
            self._env_id = (await self._call("GET", f"/environments/{self._env}/"))["id"]
        return self._env_id

    async def _segment_id(self, label: str, *, create: bool) -> int | None:
        name = f"{_LABEL_SEGMENT}{label}"
        page = await self._call("GET", f"/projects/{self._project}/segments/", params={"page_size": 100, "q": name})
        if found := next((s["id"] for s in page["results"] if s["name"] == name), None):
            return found
        if not create:
            return None
        rule = {"property": "label", "operator": "EQUAL", "value": label}
        segment = await self._call("POST", f"/projects/{self._project}/segments/", json={
            "name": name, "project": self._project,
            "rules": [{"type": "ALL", "conditions": [], "rules": [{"type": "ANY", "conditions": [rule]}]}],
        })
        return segment["id"]

    async def _options(self, feature_id: int) -> list[dict]:
        page = await self._call(
            "GET", f"/projects/{self._project}/features/{feature_id}/mv-options/", params={"page_size": 100}
        )
        if page.get("next"):
            raise RuntimeError("more than 100 variants on one flag is not supported")
        return page["results"]

    async def _put_env_state(self, feature_id: int, state: dict, value: str, allocations: Mapping[int, float]) -> None:
        # The plain PATCH endpoint 500s without environment/feature in the body;
        # the environment-scoped PUT with a full body is the one that works.
        await self._call("PUT", f"/environments/{self._env}/featurestates/{state['id']}/", json={
            "feature": feature_id,
            "environment": state["environment"],
            "enabled": state["enabled"],
            "feature_state_value": value,
            "multivariate_feature_state_values": [
                {"id": mv["id"], "multivariate_feature_option": mv["multivariate_feature_option"],
                 "percentage_allocation": allocations.get(mv["multivariate_feature_option"], mv["percentage_allocation"])}
                for mv in state["multivariate_feature_state_values"]
            ],
        })

    @staticmethod
    def _version(raw: Any) -> str | None:
        try:
            return json.loads(raw).get("version")
        except (TypeError, ValueError, AttributeError):
            return None

    # -------------------------------------------------------------------- port

    async def get_variants(self, flag_key: str) -> list[VariantState]:
        feature = await self._feature(flag_key)
        if feature is None:
            return []
        state = await self._env_state(feature["id"])
        options = {o["id"]: o["string_value"] for o in await self._options(feature["id"])}
        out: list[VariantState] = []
        for mv in state["multivariate_feature_state_values"]:
            raw = options.get(mv["multivariate_feature_option"])
            if self._version(raw):
                out.append(VariantState(PromptVariant.from_payload(json.loads(raw)), mv["percentage_allocation"]))
        if self._version(state["feature_state_value"]):
            control = 100.0 - sum(mv["percentage_allocation"] for mv in state["multivariate_feature_state_values"])
            out.insert(0, VariantState(PromptVariant.from_payload(json.loads(state["feature_state_value"])), control))
        return out

    async def upsert_variant(self, flag_key: str, variant: PromptVariant) -> None:
        value = json.dumps(variant.to_payload())
        feature = await self._feature(flag_key)
        if feature is None:
            await self._call("POST", f"/projects/{self._project}/features/", json={
                "name": flag_key, "type": "MULTIVARIATE", "initial_value": value, "default_enabled": True,
            })
            return
        state = await self._env_state(feature["id"])
        if self._version(state["feature_state_value"]) == variant.version:
            await self._put_env_state(feature["id"], state, value, {})
            return
        for option in await self._options(feature["id"]):
            if self._version(option["string_value"]) == variant.version:
                await self._call("PUT", f"/projects/{self._project}/features/{feature['id']}/mv-options/{option['id']}/",
                                 json={**option, "string_value": value, "key": variant.version})
                return
        await self._call("POST", f"/projects/{self._project}/features/{feature['id']}/mv-options/", json={
            "type": "unicode", "key": variant.version, "string_value": value,
            "default_percentage_allocation": 0, "feature": feature["id"],
        })

    async def set_weights(self, flag_key: str, weights: Mapping[str, float]) -> None:
        feature = await self._feature(flag_key)
        if feature is None:
            raise LookupError(f"flag {flag_key!r} does not exist in Flagsmith")
        state = await self._env_state(feature["id"])
        by_version = {self._version(o["string_value"]): o["id"] for o in await self._options(feature["id"])}
        control = self._version(state["feature_state_value"])
        allocations = {by_version[v]: w for v, w in weights.items() if v != control}
        # The control variant implicitly gets the remainder; check that matches what was asked.
        if control in weights and not math.isclose(100 - sum(allocations.values()), weights[control], abs_tol=0.01):
            raise ValueError("weights must sum to 100")
        await self._put_env_state(feature["id"], state, state["feature_state_value"], allocations)

    async def set_label_override(self, flag_key: str, label: str, variant: PromptVariant | None) -> None:
        feature = await self._feature(flag_key)
        if feature is None:
            raise LookupError(f"flag {flag_key!r} does not exist in Flagsmith")
        segment = await self._segment_id(label, create=variant is not None)
        if segment is None:
            return
        env_id = await self._environment_id()
        page = await self._call("GET", "/features/feature-segments/", params={"feature": feature["id"], "environment": env_id})
        # Replace rather than edit: delete any existing override, then recreate it.
        for existing in (f for f in page["results"] if f["segment"] == segment):
            await self._call("DELETE", f"/features/feature-segments/{existing['id']}/")
        if variant is None:
            return
        override = await self._call("POST", "/features/feature-segments/", json={
            "feature": feature["id"], "segment": segment, "environment": env_id,
        })
        await self._call("POST", "/features/featurestates/", json={
            "feature": feature["id"], "environment": env_id, "feature_segment": override["id"], "enabled": True,
            "feature_state_value": {"type": "unicode", "string_value": json.dumps(variant.to_payload())},
            "multivariate_feature_state_values": [],  # no split inside the label: everyone gets this version
        })

    async def list_flags(self, prefix: str) -> list[FlagInfo]:
        out: list[FlagInfo] = []
        page_no = 1
        while True:
            page = await self._call("GET", f"/projects/{self._project}/features/",
                                    params={"search": prefix, "page_size": 100, "page": page_no})
            out += [FlagInfo(f["name"], f.get("description") or "") for f in page["results"] if f["name"].startswith(prefix)]
            if not page.get("next"):
                return sorted(out, key=lambda f: f.key)
            page_no += 1

    async def set_description(self, flag_key: str, description: str) -> None:
        feature = await self._feature(flag_key)
        if feature is None:
            raise LookupError(f"flag {flag_key!r} does not exist in Flagsmith")
        await self._call("PATCH", f"/projects/{self._project}/features/{feature['id']}/", json={"description": description})

    async def get_label_overrides(self, flag_key: str) -> dict[str, str]:
        feature = await self._feature(flag_key)
        if feature is None:
            return {}
        env_id = await self._environment_id()
        page = await self._call("GET", "/features/feature-segments/", params={"feature": feature["id"], "environment": env_id})
        labels = {s["id"]: s["segment_name"][len(_LABEL_SEGMENT):] for s in page["results"]
                  if s["segment_name"].startswith(_LABEL_SEGMENT)}
        if not labels:
            return {}
        states = await self._call("GET", "/features/featurestates/", params={"environment": env_id, "feature": feature["id"]})
        out = {}
        for state in states["results"]:
            if state["feature_segment"] in labels:
                value = state["feature_state_value"]
                version = self._version(value.get("string_value") if isinstance(value, dict) else value)
                if version:
                    out[labels[state["feature_segment"]]] = version
        return out

    async def aclose(self) -> None:
        await self._http.aclose()
