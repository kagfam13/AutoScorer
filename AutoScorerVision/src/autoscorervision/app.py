"""FastAPI application factory for the AutoScorer vision service."""
from contextlib import asynccontextmanager
from typing import AsyncIterator

from fastapi import FastAPI

from autoscorervision.config import Settings
from autoscorervision.routes import register_routes
from autoscorervision.runtime import managed_services
# Re-exported: the request models are part of this module's public surface.
from autoscorervision.schemas import (  # noqa: F401
    ObservationSubmissionRequest,
    TestFixtureBoardLabelRequest,
    TestFixtureLabelRequest,
    TestFixtureStartRequest,
)


def create_app(settings: Settings | None = None) -> FastAPI:
    app_settings = settings or Settings.from_environment()

    @asynccontextmanager
    async def lifespan(app: FastAPI) -> AsyncIterator[None]:
        with managed_services(app, app_settings):
            yield

    app = FastAPI(
        title="AutoScorer Vision",
        version="0.2.0",
        description="USB camera capture, calibration and autonomous dart detection.",
        lifespan=lifespan,
    )
    register_routes(app)
    return app


app = create_app()
