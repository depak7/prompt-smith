"""Agents: each voice agent owns its own set of prompt versions.

An agent is identified by the ID in its URL (``/agents/<agent_id>/v1``) or the
``X-Agent-Id`` header. Its prompt versions live in the flag ``agent_<agent_id>``.
"""

from __future__ import annotations

import re

FLAG_PREFIX = "agent_"
DEFAULT_AGENT = "default"  # used when a request names no agent

_AGENT_ID = re.compile(r"^[a-z0-9][a-z0-9_-]{0,62}$")


def normalize_agent_id(raw: str | None) -> str:
    """Lower-case agent ID, or ``DEFAULT_AGENT`` when none is given.

    Raises ``ValueError`` for IDs that can't safely name a flag.
    """
    if raw is None or not raw.strip():
        return DEFAULT_AGENT
    agent_id = raw.strip().lower()
    if not _AGENT_ID.match(agent_id):
        raise ValueError(
            f"invalid agent id {raw!r}: use 1-63 lower-case letters, digits, '-' or '_', starting with a letter or digit"
        )
    return agent_id


def flag_key(agent_id: str) -> str:
    return f"{FLAG_PREFIX}{agent_id}"


def agent_from_flag(key: str) -> str | None:
    return key[len(FLAG_PREFIX):] if key.startswith(FLAG_PREFIX) else None


_LABEL = re.compile(r"^[a-z0-9][a-z0-9_-]{0,62}$")
_VERSION = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]{0,62}$")


def normalize_label(raw: str) -> str:
    label = raw.strip().lower()
    if not _LABEL.match(label):
        raise ValueError(f"invalid label {raw!r}: use lower-case letters, digits, '-' or '_'")
    return label


def check_version_name(name: str) -> str:
    if not _VERSION.match(name):
        raise ValueError(f"invalid version name {name!r}: use letters, digits, '.', '-' or '_' (e.g. v4-warmer)")
    return name
