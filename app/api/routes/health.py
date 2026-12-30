"""Liveness and readiness endpoints."""

from __future__ import annotations

from fastapi import APIRouter, status
from fastapi.responses import JSONResponse, Response
from prometheus_client import CONTENT_TYPE_LATEST

from app.core.logging import get_logger
from app.core.metrics import generate_latest, refresh_queue_depth_gauge
from app.services import readiness

logger = get_logger(__name__)
router = APIRouter(tags=["health"])


@router.get("/health")
def health() -> dict[str, str]:
    """Liveness check: the process is up and serving requests."""
    return {"status": "ok"}


@router.get("/ready")
def ready() -> JSONResponse:
    """Readiness check: database, message broker, and Qdrant are reachable."""
    checks: dict[str, str] = {}
    for name, probe in (
        ("database", readiness.check_database),
        ("rabbitmq", readiness.check_rabbitmq),
        ("qdrant", readiness.check_qdrant),
    ):
        try:
            probe()
            checks[name] = "ok"
        except Exception as exc:
            logger.warning(
                "readiness check failed",
                extra={"dependency": name, "error": type(exc).__name__},
            )
            checks[name] = "unavailable"

    is_ready = all(value == "ok" for value in checks.values())
    return JSONResponse(
        status_code=status.HTTP_200_OK if is_ready else status.HTTP_503_SERVICE_UNAVAILABLE,
        content={"status": "ready" if is_ready else "not_ready", "checks": checks},
    )


@router.get("/metrics", include_in_schema=False)
def metrics() -> Response:
    """Expose Prometheus metrics, refreshing RabbitMQ queue depths first."""
    refresh_queue_depth_gauge()
    return Response(content=generate_latest(), media_type=CONTENT_TYPE_LATEST)
