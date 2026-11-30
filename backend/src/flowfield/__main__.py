"""Command-line entry point: ``python -m flowfield`` serves the API with uvicorn."""

from __future__ import annotations

import uvicorn

from flowfield.config import Settings
from flowfield.server import create_app

_KEEP_ALIVE_SECONDS = 5


def main() -> None:
    """Serve the application on the host and port given by the environment."""
    settings = Settings.from_env()
    uvicorn.run(
        create_app(settings),
        host=settings.host,
        port=settings.port,
        ws_max_size=settings.ws_max_size,
        timeout_keep_alive=_KEEP_ALIVE_SECONDS,
    )


if __name__ == "__main__":
    main()
