import contextvars
import json
import logging
import sys
from datetime import UTC, datetime
from logging.handlers import RotatingFileHandler
from pathlib import Path
from typing import Any

DEFAULT_LOG_DIR = Path(__file__).resolve().parents[2] / "logs"
DEFAULT_LOG_FILE = "fraudguard.log"
DEFAULT_ERROR_LOG_FILE = "error.log"
DEFAULT_MAX_BYTES = 10_485_760  # 10 MiB
DEFAULT_BACKUP_COUNT = 5

correlation_id: contextvars.ContextVar[str | None] = contextvars.ContextVar(
    "correlation_id", default=None
)


class JsonFormatter(logging.Formatter):
    """Render log records as single-line JSON for machine-readable logs."""

    def format(self, record: logging.LogRecord) -> str:
        """Serialize a log record, including any current correlation ID."""
        payload: dict[str, Any] = {
            "timestamp": datetime.fromtimestamp(record.created, tz=UTC).isoformat(),
            "level": record.levelname,
            "logger": record.name,
            "message": record.getMessage(),
        }
        cid = correlation_id.get()
        if cid is not None:
            payload["correlation_id"] = cid
        if record.exc_info:
            payload["exception"] = self.formatException(record.exc_info)
        for key, value in record.__dict__.items():
            if key in _RESERVED_ATTRS or key.startswith("_"):
                continue
            payload[key] = value
        return json.dumps(payload, default=str)


_RESERVED_ATTRS = frozenset(
    {
        "args",
        "asctime",
        "created",
        "exc_info",
        "exc_text",
        "filename",
        "funcName",
        "levelname",
        "levelno",
        "lineno",
        "message",
        "module",
        "msecs",
        "msg",
        "name",
        "pathname",
        "process",
        "processName",
        "relativeCreated",
        "stack_info",
        "taskName",
        "thread",
        "threadName",
    }
)


def _close_existing_handlers(root: logging.Logger) -> None:
    """Close and detach existing handlers to avoid leaked file descriptors."""
    for existing in list(root.handlers):
        root.removeHandler(existing)
        try:
            if isinstance(existing, logging.FileHandler):
                existing.close()
        except OSError:
            pass


def configure_logging(
    level: str = "INFO",
    *,
    log_dir: str | Path | None = None,
    log_filename: str = DEFAULT_LOG_FILE,
    error_filename: str = DEFAULT_ERROR_LOG_FILE,
    log_to_file: bool = True,
    max_bytes: int = DEFAULT_MAX_BYTES,
    backup_count: int = DEFAULT_BACKUP_COUNT,
) -> None:
    """Configure root logging to emit JSON to stdout and rotating files in `logs/`.

    Args:
        level: Root log level name (e.g. ``"INFO"``, ``"DEBUG"``).
        log_dir: Directory for log files. Defaults to ``<project_root>/logs``.
        log_filename: Filename for the service's full JSON log stream.
        error_filename: Filename for ``ERROR`` and above records.
        log_to_file: When False, only attach the stdout handler.
        max_bytes: Maximum size per log file before rotation.
        backup_count: Number of rotated backup files to retain.
    """
    formatter = JsonFormatter()
    numeric_level = getattr(logging, level.upper(), logging.INFO)

    root = logging.getLogger()
    _close_existing_handlers(root)

    stream_handler = logging.StreamHandler(sys.stdout)
    stream_handler.setFormatter(formatter)
    root.addHandler(stream_handler)

    if log_to_file:
        target_dir = Path(log_dir) if log_dir is not None else DEFAULT_LOG_DIR
        target_dir.mkdir(parents=True, exist_ok=True)

        app_file_handler = RotatingFileHandler(
            target_dir / log_filename,
            maxBytes=max_bytes,
            backupCount=backup_count,
            encoding="utf-8",
        )
        app_file_handler.setLevel(numeric_level)
        app_file_handler.setFormatter(formatter)
        root.addHandler(app_file_handler)

        error_file_handler = RotatingFileHandler(
            target_dir / error_filename,
            maxBytes=max_bytes,
            backupCount=backup_count,
            encoding="utf-8",
            delay=True,
        )
        error_file_handler.setLevel(logging.ERROR)
        error_file_handler.setFormatter(formatter)
        root.addHandler(error_file_handler)

    root.setLevel(numeric_level)


def get_logger(name: str) -> logging.Logger:
    """Return a named logger; callers should avoid logging secrets or PII."""
    return logging.getLogger(name)
