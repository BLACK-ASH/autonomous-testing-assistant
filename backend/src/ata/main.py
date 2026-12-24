from __future__ import annotations

import uvicorn

from ata.core.config import get_settings


def run() -> None:
    settings = get_settings()
    uvicorn.run(
        "ata.api.app:create_app",
        factory=True,
        host=settings.api_host,
        port=settings.api_port,
        reload=False,
        log_level=settings.log_level.lower(),
    )


if __name__ == "__main__":
    run()
