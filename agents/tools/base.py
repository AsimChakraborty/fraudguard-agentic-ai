"""Validated, role-gated tool execution for the investigation agent."""

from __future__ import annotations

import time
from collections.abc import Mapping
from typing import Any

from pydantic import BaseModel, ValidationError
from sqlalchemy import text
from sqlalchemy.exc import SQLAlchemyError

from agents.tools.context import ToolContext
from app.core.enums import Role


class ToolError(Exception):
    """Base class for expected tool failures (safe to record as missing evidence)."""


class ToolInputError(ToolError):
    """Raised when tool input fails Pydantic validation."""


class ToolPermissionError(ToolError):
    """Raised when the caller role or allowed scope forbids a tool operation."""


class ToolNotFoundError(ToolError):
    """Raised when a requested record does not exist."""


class ToolExecutionError(ToolError):
    """Raised when a tool fails while querying or persisting data."""


class ToolTimeoutError(ToolError):
    """Raised when a tool exceeds its execution budget."""


class Tool[InputT: BaseModel]:
    """Base class for an approved agent tool with validated input."""

    name: str = "tool"
    input_model: type[InputT]
    allowed_roles: frozenset[Role] = frozenset(
        {Role.INVESTIGATOR, Role.ADMIN, Role.AUDITOR}
    )
    timeout_seconds: float = 5.0

    def run(self, payload: InputT, ctx: ToolContext) -> dict[str, Any]:
        """Execute the tool and return a JSON-serializable result."""
        raise NotImplementedError


def _validation_message(exc: ValidationError) -> str:
    parts = []
    for error in exc.errors(include_url=False, include_input=False):
        location = ".".join(str(part) for part in error.get("loc", ())) or "input"
        parts.append(f"{location}: {error.get('msg', 'invalid value')}")
    return "; ".join(parts) or "invalid input"


def _apply_statement_timeout(ctx: ToolContext, timeout_seconds: float) -> None:
    """Bound PostgreSQL query time for the current transaction when supported."""
    try:
        bind = ctx.db.get_bind()
        if bind is None or bind.dialect.name != "postgresql":
            return
        milliseconds = max(1, int(timeout_seconds * 1000))
        ctx.db.execute(text(f"SET LOCAL statement_timeout = {milliseconds}"))
    except SQLAlchemyError:
        ctx.db.rollback()


def execute_tool(
    tool: Tool[Any],
    payload: Mapping[str, Any] | BaseModel,
    ctx: ToolContext,
) -> dict[str, Any]:
    """Validate input, enforce RBAC, run with a timeout, and map expected errors."""
    from app.core.metrics import observe_tool_call

    started = time.monotonic()
    ok = False
    try:
        if isinstance(payload, tool.input_model):
            validated = payload
        else:
            try:
                validated = tool.input_model.model_validate(payload)
            except ValidationError as exc:
                raise ToolInputError(_validation_message(exc)) from exc

        if ctx.principal.role not in tool.allowed_roles:
            raise ToolPermissionError(
                f"role {ctx.principal.role.value!r} is not allowed to call {tool.name}"
            )

        timeout = min(tool.timeout_seconds, ctx.timeout_seconds)
        _apply_statement_timeout(ctx, timeout)
        try:
            result = tool.run(validated, ctx)
        except ToolError:
            raise
        except SQLAlchemyError as exc:
            ctx.db.rollback()
            raise ToolExecutionError(f"{tool.name} database error: {type(exc).__name__}") from exc
        elapsed = time.monotonic() - started
        if elapsed > timeout:
            raise ToolTimeoutError(f"{tool.name} exceeded {timeout:.1f}s timeout")
        if not isinstance(result, dict):
            raise ToolExecutionError(f"{tool.name} returned a non-object result")
        ok = True
        return result
    finally:
        observe_tool_call(tool.name, ok=ok, duration_seconds=time.monotonic() - started)
