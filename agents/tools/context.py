"""Shared execution context for investigation agent tools (FR-05)."""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime
from typing import TYPE_CHECKING, Any

from sqlalchemy.orm import Session

from app.core.security import Principal

if TYPE_CHECKING:
    from agents.tools.policies import PolicyRetriever


@dataclass(slots=True)
class ToolContext:
    """Database, identity, scope, and resource bounds passed to every tool call."""

    db: Session
    principal: Principal
    case_id: str | None = None
    allowed_customer_id: str | None = None
    reference_timestamp: datetime | None = None
    excluded_transaction_id: str | None = None
    agent_run_id: str | None = None
    prompt_version: str | None = None
    policy_retriever: PolicyRetriever | None = None
    max_results: int = 25
    timeout_seconds: float = 5.0
    extra: dict[str, Any] | None = None
