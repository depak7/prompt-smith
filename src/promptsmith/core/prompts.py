"""Apply a PromptVariant to an OpenAI-style ``messages`` list."""

from __future__ import annotations

import re
from collections.abc import Mapping
from typing import Any

from promptsmith.core.models import PromptVariant

_VAR = re.compile(r"\{\{\s*([A-Za-z0-9_]+)\s*\}\}")


def render(template: str, variables: Mapping[str, Any]) -> str:
    """Fill ``{{name}}`` placeholders; unknown names are left untouched."""
    return _VAR.sub(lambda m: str(variables.get(m.group(1), m.group(0))), template)


def apply_prompt(
    messages: list[dict[str, Any]], variant: PromptVariant, variables: Mapping[str, Any]
) -> list[dict[str, Any]]:
    """Replace the leading system message(s) with the variant's prompt.

    System messages the framework injects later in the conversation are kept.
    """
    if not variant.system_prompt:
        return messages
    lead = 0
    while lead < len(messages) and messages[lead].get("role") in ("system", "developer"):
        lead += 1
    return [{"role": "system", "content": render(variant.system_prompt, variables)}, *messages[lead:]]
