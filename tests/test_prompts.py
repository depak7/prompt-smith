import pytest

from promptsmith.core.models import PromptVariant
from promptsmith.core.prompts import apply_prompt, render

MSGS = [
    {"role": "system", "content": "base"},
    {"role": "developer", "content": "more base"},
    {"role": "user", "content": "hi"},
    {"role": "system", "content": "injected mid-call context"},
]


def test_render_fills_known_and_keeps_unknown():
    assert render("Hi {{name}}, {{ missing }}", {"name": "Ada"}) == "Hi Ada, {{ missing }}"


def test_replaces_only_leading_system_block():
    out = apply_prompt(MSGS, PromptVariant("v", system_prompt="P for {{agent_id}}"), {"agent_id": "bot"})
    assert out == [{"role": "system", "content": "P for bot"}, *MSGS[2:]]


def test_inserts_system_when_conversation_has_none():
    out = apply_prompt([{"role": "user", "content": "hi"}], PromptVariant("v", system_prompt="P"), {})
    assert out == [{"role": "system", "content": "P"}, {"role": "user", "content": "hi"}]


def test_variant_without_prompt_leaves_messages_untouched():
    assert apply_prompt(MSGS, PromptVariant("fallback"), {}) is MSGS


def test_payload_roundtrip():
    variant = PromptVariant.from_payload({"version": "v2", "system_prompt": "s", "temperature": 0.1, "max_tokens": 80})
    assert PromptVariant.from_payload(variant.to_payload()) == variant


def test_payload_without_version_is_rejected():
    with pytest.raises(ValueError):
        PromptVariant.from_payload({"system_prompt": "s"})
