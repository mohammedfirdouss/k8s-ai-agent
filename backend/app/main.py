"""Application entry point.

Creates and configures the FastAPI application:
- CORS (origins come from settings, default http://localhost:3000)
- Allowed hosts (from settings, default this machine only: there is no login)
- Logging via loguru
- API routes
"""

import sqlite3
import sys

from fastapi import FastAPI, Request
from fastapi.middleware.cors import CORSMiddleware
from fastapi.middleware.trustedhost import TrustedHostMiddleware
from fastapi.responses import JSONResponse
from loguru import logger

from app.api.routes import router as api_router
from app.core.config import settings
from app.services.history import database_path


def configure_logging() -> None:
    """Set up loguru as the application logger."""
    logger.remove()  # remove the default handler so we control the format
    logger.add(
        sys.stderr,
        level="INFO",
        format="{time:YYYY-MM-DD HH:mm:ss} | {level: <8} | {name}:{function} - {message}",
    )


def history_unavailable(_request: Request, exc: Exception) -> JSONResponse:
    """The history file can't be read or written (disk full, bad path...)."""
    logger.error("History database error: {}", exc)
    return JSONResponse(status_code=503, content={"detail": "Investigation history is unavailable."})


def create_app() -> FastAPI:
    """Application factory: build and return the FastAPI app."""
    configure_logging()

    app = FastAPI(
        title="AI Kubernetes Troubleshooting Agent",
        description="Backend API for AI-assisted Kubernetes troubleshooting.",
        version="0.1.0",
    )

    app.add_middleware(
        CORSMiddleware,
        allow_origins=settings.cors_origins_list,
        allow_credentials=True,
        allow_methods=["*"],
        allow_headers=["*"],
    )

    # Added last, so it runs first.
    app.add_middleware(TrustedHostMiddleware, allowed_hosts=settings.allowed_hosts_list, www_redirect=False)

    app.add_exception_handler(sqlite3.Error, history_unavailable)
    app.include_router(api_router)

    logger.info("Application configured. Allowed CORS origins: {}", settings.cors_origins_list)
    logger.info("Investigation history: {}", database_path())
    logger.warning(
        "There is no login: anyone who can reach this backend can use it. Answering only requests to {}.",
        settings.allowed_hosts_list,
    )
    return app


app = create_app()
