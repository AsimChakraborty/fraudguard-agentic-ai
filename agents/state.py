"""Typed LangGraph state for the investigation agent (FR-04)."""

from __future__ import annotations

from typing import Any, TypedDict


class InvestigationState(TypedDict, total=False):
    """Serializable state carried between investigation graph nodes."""

    case_id: str
    transaction_id: str
    agent_run_id: str
    prompt_version: str
    case: dict[str, Any]
    transaction: dict[str, Any]
    prediction: dict[str, Any]
    evidence: dict[str, Any]
    evidence_ids: list[str]
    tool_calls: list[dict[str, Any]]
    analysis: dict[str, Any]
    draft_report: dict[str, Any]
    report: dict[str, Any]
    persisted: dict[str, Any]
    errors: list[str]
    missing_evidence: list[str]
    step_count: int
