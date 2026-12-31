import logging

import uvicorn

from autoscorervision.config import Settings
from autoscorervision.server import GRACEFUL_SHUTDOWN_SECONDS, LiveStreamAwareServer


def main() -> None:
    logging.basicConfig(level=logging.INFO)
    settings = Settings.from_environment()
    # Imported here: creating the app reads the environment.
    from autoscorervision.app import app

    config = uvicorn.Config(
        app,
        host=settings.host,
        port=settings.port,
        log_level="info",
        timeout_graceful_shutdown=GRACEFUL_SHUTDOWN_SECONDS,
    )
    LiveStreamAwareServer(config).run()


if __name__ == "__main__":
    main()
