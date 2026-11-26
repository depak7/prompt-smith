"""``promptsmith`` runs the gateway; ``promptsmith migrate`` applies database migrations."""

from __future__ import annotations

import asyncio
import sys

import uvicorn

from promptsmith.config import Settings


def main() -> None:
    settings = Settings()
    if sys.argv[1:] == ["migrate"]:
        from promptsmith.adapters.store.postgres import migrate

        if not settings.database_url:
            sys.exit("PROMPTSMITH_DATABASE_URL is not set")
        print("applied:", asyncio.run(migrate(settings.database_url)) or "nothing (up to date)")
        return
    uvicorn.run(
        "promptsmith.app:create_app",
        factory=True,
        host=settings.host,
        port=settings.port,
        log_level=settings.log_level.lower(),
        # One event loop per process; scale with replicas, not threads.
        loop="uvloop",
        http="httptools",
    )


if __name__ == "__main__":
    main()
