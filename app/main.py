"""FastAPI application entrypoint for FraudGuard."""

from __future__ import annotations

from pathlib import Path

from fastapi import FastAPI
from fastapi.responses import RedirectResponse
from fastapi.staticfiles import StaticFiles

from app.api.routes import cases, health, transactions
from app.core.config import Settings, get_settings
from app.core.logging import configure_logging
from app.core.metrics import MetricsMiddleware
from app.core.middleware import RateLimitMiddleware, RequestSizeLimitMiddleware

API_PREFIX = "/api/v1"
UI_DIR = Path(__file__).resolve().parents[1] / "ui"


def create_app(settings: Settings | None = None) -> FastAPI:
    """Create and configure the FastAPI application."""
    resolved = settings or get_settings()
    configure_logging(
        resolved.log_level,
        log_dir=resolved.log_dir_full_path,
        log_filename="api.log",
        log_to_file=resolved.log_to_file,
        max_bytes=resolved.log_max_bytes,
        backup_count=resolved.log_backup_count,
    )

    app = FastAPI(title="FraudGuard", version="0.1.0")
    app.add_middleware(
        RateLimitMiddleware,
        max_requests=resolved.rate_limit_per_minute,
        window_seconds=60.0,
    )
    app.add_middleware(RequestSizeLimitMiddleware, max_bytes=resolved.max_request_body_bytes)
    app.add_middleware(MetricsMiddleware)

    app.include_router(health.router)
    app.include_router(transactions.router, prefix=API_PREFIX)
    app.include_router(cases.router, prefix=API_PREFIX)

    @app.get("/", include_in_schema=False)
    def root() -> RedirectResponse:
        return RedirectResponse("/ui/")

    if UI_DIR.is_dir():
        app.mount("/ui", StaticFiles(directory=UI_DIR, html=True), name="ui")
    return app


app = create_app()
