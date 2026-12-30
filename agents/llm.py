"""Groq API LLM client with timeout, bounded retries, and explicit failures."""

from __future__ import annotations

import json
import re
import time
from collections.abc import Callable
from typing import Any, Protocol

import groq

from agents.errors import LLMInvalidOutputError, LLMUnavailableError
from app.core.config import Settings, get_settings
from app.core.logging import get_logger

logger = get_logger("agents.llm")

_FENCE_PATTERN = re.compile(r"^```(?:json)?\s*|\s*```$", re.IGNORECASE)


class LLMClient(Protocol):
    """Interface used by graph nodes to request structured JSON completions."""

    def complete_json(self, *, system: str, user: str) -> dict[str, Any]: ...


def parse_json_object(content: str | None) -> dict[str, Any]:
    """Parse an LLM response into a JSON object, tolerating code fences."""
    if not content:
        raise ValueError("empty LLM response")
    cleaned = _FENCE_PATTERN.sub("", content.strip()).strip()
    parsed = json.loads(cleaned)
    if not isinstance(parsed, dict):
        raise ValueError("LLM response must be a JSON object")
    return parsed


def _is_retryable(exc: Exception) -> bool:
    if isinstance(
        exc,
        (
            groq.AuthenticationError,
            groq.PermissionDeniedError,
            groq.BadRequestError,
        ),
    ):
        return False
    if isinstance(
        exc,
        (
            groq.APIConnectionError,
            groq.APITimeoutError,
            groq.RateLimitError,
            groq.InternalServerError,
            TimeoutError,
            ConnectionError,
            OSError,
        ),
    ):
        return True
    if isinstance(exc, groq.APIStatusError):
        return int(getattr(exc, "status_code", 0)) >= 500
    return False


class GroqLLMClient:
    """Groq chat-completions client returning parsed JSON objects.

    The API key is read from settings and never logged. Requests time out, retry
    transient failures with bounded exponential backoff, and raise
    `LLMUnavailableError` so the worker can mark the case `error` for manual
    follow-up or retry delivery.
    """

    def __init__(
        self,
        *,
        api_key: str,
        model: str,
        timeout_seconds: float = 20.0,
        max_attempts: int = 3,
        backoff_seconds: float = 0.5,
        client: Any | None = None,
        sleep: Callable[[float], None] = time.sleep,
    ) -> None:
        self._api_key = api_key
        self._model = model
        self._timeout_seconds = timeout_seconds
        self._max_attempts = max(1, max_attempts)
        self._backoff_seconds = max(0.0, backoff_seconds)
        self._sleep = sleep
        self._client = client
        if self._client is None and api_key:
            self._client = groq.Groq(api_key=api_key, timeout=timeout_seconds)

    @classmethod
    def from_settings(cls, settings: Settings | None = None) -> GroqLLMClient:
        """Build the Groq client from environment-backed settings."""
        resolved = settings or get_settings()
        return cls(
            api_key=resolved.groq_api_key,
            model=resolved.groq_model,
            timeout_seconds=resolved.groq_timeout_seconds,
            max_attempts=resolved.groq_max_attempts,
        )

    def _call_once(self, system: str, user: str) -> dict[str, Any]:
        response = self._client.chat.completions.create(
            model=self._model,
            messages=[
                {"role": "system", "content": system},
                {"role": "user", "content": user},
            ],
            temperature=0,
            response_format={"type": "json_object"},
            timeout=self._timeout_seconds,
        )
        choices = getattr(response, "choices", None) or []
        if not choices:
            raise ValueError("LLM response has no choices")
        message = getattr(choices[0], "message", None)
        content = getattr(message, "content", None)
        return parse_json_object(content)

    def complete_json(self, *, system: str, user: str) -> dict[str, Any]:
        """Request one JSON-object completion, retrying transient failures."""
        from app.core.metrics import observe_llm_request

        if self._client is None:
            raise LLMUnavailableError("GROQ_API_KEY is not configured")

        started = time.monotonic()
        ok = False
        try:
            last_error: Exception | None = None
            for attempt in range(1, self._max_attempts + 1):
                try:
                    result = self._call_once(system, user)
                    ok = True
                    return result
                except ValueError as exc:
                    last_error = exc
                    logger.warning(
                        "invalid JSON from Groq",
                        extra={"attempt": attempt, "error": type(exc).__name__},
                    )
                except Exception as exc:
                    last_error = exc
                    if not _is_retryable(exc):
                        logger.error(
                            "non-retryable Groq API error",
                            extra={"attempt": attempt, "error": type(exc).__name__},
                        )
                        raise LLMUnavailableError(
                            f"Groq API request failed: {type(exc).__name__}"
                        ) from exc
                    logger.warning(
                        "transient Groq API error",
                        extra={"attempt": attempt, "error": type(exc).__name__},
                    )
                if attempt < self._max_attempts:
                    self._sleep(self._backoff_seconds * (2 ** (attempt - 1)))

            if isinstance(last_error, ValueError):
                raise LLMInvalidOutputError(
                    f"Groq returned invalid JSON after {self._max_attempts} attempts"
                ) from last_error
            raise LLMUnavailableError(
                f"Groq API unavailable after {self._max_attempts} attempts"
            ) from last_error
        finally:
            observe_llm_request(ok=ok, duration_seconds=time.monotonic() - started)
