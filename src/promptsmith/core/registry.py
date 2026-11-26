"""Prompt registry: a validating front door to the flag system, which is the single
source of truth for prompt versions and traffic weights."""

from __future__ import annotations

import math
from collections.abc import Mapping

from promptsmith.core.models import PromptVariant
from promptsmith.core.ports import RolloutControlPlane, VariantState


class RegistryError(ValueError):
    """Invalid request against the registry (maps to HTTP 4xx)."""


class PromptRegistry:
    def __init__(self, control_plane: RolloutControlPlane):
        self.control_plane = control_plane

    async def list(self, flag_key: str) -> list[VariantState]:
        return await self.control_plane.get_variants(flag_key)

    async def save_version(self, flag_key: str, variant: PromptVariant) -> None:
        """Create or overwrite a version. A new flag's first version gets 100%, later ones 0%."""
        await self.control_plane.upsert_variant(flag_key, variant)

    async def set_weights(self, flag_key: str, weights: Mapping[str, float]) -> None:
        known = {s.variant.version for s in await self.control_plane.get_variants(flag_key)}
        if unknown := set(weights) - known:
            raise RegistryError(f"unknown versions: {sorted(unknown)}")
        if missing := known - set(weights):
            raise RegistryError(f"weights missing for versions: {sorted(missing)}")
        if any(w < 0 for w in weights.values()) or not math.isclose(sum(weights.values()), 100, abs_tol=0.01):
            raise RegistryError("weights must be >= 0 and sum to 100")
        await self.control_plane.set_weights(flag_key, weights)
