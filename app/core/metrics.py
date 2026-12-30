"""Prometheus metrics and ASGI middleware for FraudGuard (Phase 7)."""

from __future__ import annotations

import base64
import logging
import re
import time
from urllib.parse import quote, urlparse

import httpx
from prometheus_client import Counter, Gauge, Histogram, generate_latest  # noqa: F401
from starlette.types import ASGIApp, Message, Receive, Scope, Send

from app.core.config import Settings, get_settings
from app.messaging.queues import QueueTopology, dlq, retry_queue, work_queue

logger = logging.getLogger(__name__)

# --- HTTP API ---------------------------------------------------------------
HTTP_REQUESTS_TOTAL = Counter(
    "fraudguard_http_requests_total",
    "Total HTTP requests handled by the API.",
    ["method", "path", "status"],
)
HTTP_REQUEST_ERRORS_TOTAL = Counter(
    "fraudguard_http_request_errors_total",
    "Total HTTP API responses with status >= 400.",
    ["method", "path"],
)
HTTP_REQUEST_DURATION_SECONDS = Histogram(
    "fraudguard_http_request_duration_seconds",
    "HTTP request latency in seconds.",
    ["method", "path"],
)

# --- Model / scoring --------------------------------------------------------
PREDICTIONS_TOTAL = Counter(
    "fraudguard_predictions_total",
    "Stored model predictions by routed risk band.",
    ["risk_band"],
)
SCORING_WORKER_MESSAGES_TOTAL = Counter(
    "fraudguard_worker_messages_total",
    "Worker message outcomes by queue and disposition.",
    ["queue", "status"],
)
WORKER_RETRIES_TOTAL = Counter(
    "fraudguard_worker_retries_total",
    "Jobs scheduled for retry by queue.",
    ["queue"],
)
WORKER_DLQ_TOTAL = Counter(
    "fraudguard_worker_dlq_total",
    "Jobs dead-lettered by queue.",
    ["queue"],
)
QUEUE_DEPTH = Gauge(
    "fraudguard_rabbitmq_queue_depth",
    "Ready message count in a RabbitMQ queue (refreshed on scrape).",
    ["queue"],
)

# --- Investigation agent ----------------------------------------------------
AGENT_RUNS_TOTAL = Counter(
    "fraudguard_agent_runs_total",
    "Investigation agent runs by outcome.",
    ["status"],
)
AGENT_RUN_DURATION_SECONDS = Histogram(
    "fraudguard_agent_run_duration_seconds",
    "Investigation agent run duration in seconds.",
)
TOOL_CALLS_TOTAL = Counter(
    "fraudguard_tool_calls_total",
    "Agent tool invocations by tool and status.",
    ["tool", "status"],
)
TOOL_CALL_DURATION_SECONDS = Histogram(
    "fraudguard_tool_call_duration_seconds",
    "Agent tool invocation duration in seconds.",
    ["tool"],
)
LLM_REQUESTS_TOTAL = Counter(
    "fraudguard_llm_requests_total",
    "Groq LLM completion requests by outcome.",
    ["status"],
)
LLM_REQUEST_DURATION_SECONDS = Histogram(
    "fraudguard_llm_request_duration_seconds",
    "Groq LLM completion latency in seconds.",
)

_KNOWN_STATIC_PATHS = frozenset(
    {
        "/health",
        "/ready",
        "/metrics",
        "/api/v1/transactions",
        "/api/v1/cases",
    }
)
_TRANSACTION_PATH = re.compile(r"^/api/v1/transactions/[^/]+(/prediction)?$")
_CASE_PATH = re.compile(r"^/api/v1/cases/[^/]+(/(report|review))?$")


def _path_template(scope: Scope, path: str) -> str:
    route = scope.get("route")
    route_path = getattr(route, "path", None)
    if isinstance(route_path, str) and route_path:
        if route_path in _KNOWN_STATIC_PATHS or route_path.startswith("/api/"):
            return route_path
        return f"/api/v1{route_path}" if route_path.startswith("/") else route_path
    if path in _KNOWN_STATIC_PATHS:
        return path
    if _TRANSACTION_PATH.match(path):
        suffix = "/prediction" if path.endswith("/prediction") else ""
        return f"/api/v1/transactions/{{transaction_id}}{suffix}"
    if _CASE_PATH.match(path):
        match = _CASE_PATH.match(path)
        suffix = match.group(1) if match else ""
        return f"/api/v1/cases/{{case_id}}{suffix}"
    return "unmatched"


def record_http_request(
    *, method: str, path: str, status: int, duration_seconds: float
) -> None:
    HTTP_REQUESTS_TOTAL.labels(method=method, path=path, status=str(status)).inc()
    if status >= 400:
        HTTP_REQUEST_ERRORS_TOTAL.labels(method=method, path=path).inc()
    HTTP_REQUEST_DURATION_SECONDS.labels(method=method, path=path).observe(duration_seconds)


class MetricsMiddleware:
    """Record HTTP request counts, error counts, and latency per route template."""

    def __init__(self, app: ASGIApp) -> None:
        self.app = app

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] != "http" or scope.get("path") == "/metrics":
            await self.app(scope, receive, send)
            return

        started = time.perf_counter()
        status_code = 500
        recorded = False

        def _record(status: int) -> None:
            nonlocal recorded
            if recorded:
                return
            recorded = True
            record_http_request(
                method=scope.get("method", "GET"),
                path=_path_template(scope, scope.get("path", "")),
                status=status,
                duration_seconds=time.perf_counter() - started,
            )

        async def capturing_send(message: Message) -> None:
            nonlocal status_code
            if message["type"] == "http.response.start":
                status_code = int(message["status"])
                _record(status_code)
            await send(message)

        try:
            await self.app(scope, receive, capturing_send)
        except Exception:
            _record(500)
            raise
        finally:
            _record(status_code)


def _management_base_url(settings: Settings) -> str:
    return settings.rabbitmq_management_url.rstrip("/")


def _management_auth_headers(rabbitmq_url: str) -> dict[str, str]:
    parsed = urlparse(rabbitmq_url)
    if not parsed.username:
        return {}
    credentials = f"{parsed.username}:{parsed.password or ''}".encode()
    token = base64.b64encode(credentials).decode("ascii")
    return {"Authorization": f"Basic {token}"}


def refresh_queue_depth_gauge(
    settings: Settings | None = None,
    *,
    timeout_seconds: float = 1.0,
) -> bool:
    """Query the RabbitMQ management API and update queue depth gauges.

    Returns True when refreshed successfully. Failures are swallowed so the
    metrics endpoint stays available when RabbitMQ is degraded.
    """
    resolved = settings or get_settings()
    names = queue_names()

    base = _management_base_url(resolved)
    auth = _management_auth_headers(resolved.rabbitmq_url)
    vhost = quote(urlparse(resolved.rabbitmq_url).path or "/", safe="")
    ok = True
    try:
        with httpx.Client(timeout=timeout_seconds) as client:
            for name in names:
                response = client.get(
                    f"{base}/api/queues/{vhost}/{quote(name, safe='')}",
                    headers=auth,
                )
                if response.status_code == 200:
                    data = response.json()
                    depth = data.get("messages_ready", data.get("messages", 0))
                    QUEUE_DEPTH.labels(queue=name).set(float(depth or 0))
                else:
                    ok = False
    except Exception as exc:
        logger.debug("RabbitMQ queue depth refresh failed: %s", type(exc).__name__)
        ok = False
    return ok


def queue_names() -> list[str]:
    """Expose the queue names tracked by the queue-depth gauge."""
    topology = QueueTopology()
    names: list[str] = []
    for job in topology.jobs:
        names.append(work_queue(job))
        names.append(dlq(job))
        for attempt in range(1, topology.policy.max_attempts):
            names.append(retry_queue(job, attempt))
    return names


def observe_worker_outcome(queue: str, status: str) -> None:
    SCORING_WORKER_MESSAGES_TOTAL.labels(queue=queue, status=status).inc()


def observe_retry(queue: str) -> None:
    WORKER_RETRIES_TOTAL.labels(queue=queue).inc()


def observe_dlq(queue: str) -> None:
    WORKER_DLQ_TOTAL.labels(queue=queue).inc()


def observe_prediction(risk_band: str) -> None:
    PREDICTIONS_TOTAL.labels(risk_band=risk_band).inc()


def observe_agent_run(status: str, duration_seconds: float) -> None:
    AGENT_RUNS_TOTAL.labels(status=status).inc()
    AGENT_RUN_DURATION_SECONDS.observe(duration_seconds)


def observe_tool_call(tool: str, *, ok: bool, duration_seconds: float) -> None:
    TOOL_CALLS_TOTAL.labels(tool=tool, status="ok" if ok else "error").inc()
    TOOL_CALL_DURATION_SECONDS.labels(tool=tool).observe(duration_seconds)


def observe_llm_request(*, ok: bool, duration_seconds: float) -> None:
    LLM_REQUESTS_TOTAL.labels(status="success" if ok else "error").inc()
    LLM_REQUEST_DURATION_SECONDS.observe(duration_seconds)


__all__ = [
    "AGENT_RUNS_TOTAL",
    "QUEUE_DEPTH",
    "MetricsMiddleware",
    "generate_latest",
    "observe_agent_run",
    "observe_dlq",
    "observe_llm_request",
    "observe_prediction",
    "observe_retry",
    "observe_tool_call",
    "observe_worker_outcome",
    "queue_names",
    "refresh_queue_depth_gauge",
]
