"""Typed errors raised by the investigation agent and graph."""

from __future__ import annotations


class AgentError(Exception):
    """Base class for investigation agent failures."""


class PermanentInvestigationError(AgentError):
    """Raised when retrying an investigation cannot succeed (missing records)."""


class AgentStepLimitError(AgentError):
    """Raised when the graph exceeds its bounded step budget."""


class AgentTimeoutError(AgentError):
    """Raised when the graph exceeds its bounded execution time."""


class ReportValidationError(AgentError):
    """Raised when the drafted report does not satisfy the report schema."""


class LLMError(AgentError):
    """Base class for LLM client failures."""


class LLMUnavailableError(LLMError):
    """Raised when the Groq API cannot be reached or rejects the request."""


class LLMInvalidOutputError(LLMError):
    """Raised when the LLM response is not a valid JSON object."""
