"""FastAPI application factory for the Code Factory foundation."""

from __future__ import annotations

import logging

from fastapi import FastAPI
from fastapi.middleware.cors import CORSMiddleware

from . import __version__
from .api.errors import install_error_handlers
from .api.routes.health import router as health_router
from .core.config import Settings, load_settings
from .core.logging import configure_logging
from .storage.filesystem import JsonFileStorage

logger = logging.getLogger(__name__)


def create_app(settings: Settings | None = None) -> FastAPI:
    """Build the application; kept as a factory to avoid import-time side effects."""
    settings = settings or load_settings()
    configure_logging(settings)

    app = FastAPI(title=settings.app_name, version=__version__)
    app.state.settings = settings
    app.state.storage = JsonFileStorage(settings.storage_root)

    app.add_middleware(
        CORSMiddleware,
        allow_origins=settings.cors_origin_list,
        allow_credentials=True,
        allow_methods=["*"],
        allow_headers=["*"],
    )

    install_error_handlers(app)
    app.include_router(health_router, prefix=settings.api_prefix)

    logger.info(
        "application_configured",
        extra={"context": {"environment": settings.app_env, "api_prefix": settings.api_prefix}},
    )
    return app
