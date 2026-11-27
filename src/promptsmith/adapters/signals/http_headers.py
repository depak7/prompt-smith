"""Generic CallSignals: plain HTTP headers, the URL path, or the OpenAI ``user`` field.

    X-Call-Id, X-User-Id, X-Agent-Id, X-Label        (headers)
    /agents/{agent_id}/v1/chat/completions           (path: base_url-only clients)
"""

from __future__ import annotations

from promptsmith.core.models import CallContext
from promptsmith.core.ports import RequestMeta


class HeaderSignals:
    def extract(self, request: RequestMeta) -> CallContext:
        h = request.headers
        user = request.body.get("user")
        return CallContext(
            call_id=h.get("x-call-id") or None,
            user_id=h.get("x-user-id") or (user if isinstance(user, str) and user else None),
            agent_id=request.path_params.get("agent_id") or h.get("x-agent-id") or None,
            label=(h.get("x-label") or "").strip().lower() or None,
        )
