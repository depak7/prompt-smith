"""Vendor-neutral core.

Nothing in this package may import a web framework, HTTP client, flag SDK or
LLM SDK. Integrations live in ``promptsmith.adapters`` and plug in through the
Protocols in ``promptsmith.core.ports``. Enforced by import-linter.
"""
