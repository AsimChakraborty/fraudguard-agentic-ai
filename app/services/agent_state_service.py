"""Resumable per-case state persistence for the investigation agent."""

from __future__ import annotations

import uuid
from datetime import UTC, datetime
from typing import Any

from sqlalchemy import select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from app.db.models import InvestigationAgentState


def make_agent_run_id() -> str:
    """Create a unique identifier for one investigation agent run."""
    return f"run_{uuid.uuid4().hex[:16]}"


def get_state(db: Session, case_id: str) -> InvestigationAgentState | None:
    """Return the persisted agent checkpoint for `case_id`, if any."""
    return db.scalar(
        select(InvestigationAgentState).where(InvestigationAgentState.case_id == case_id)
    )


def start_or_resume(
    db: Session,
    case_id: str,
    *,
    prompt_version: str,
    initial_state: dict[str, Any],
) -> InvestigationAgentState:
    """Return an in-progress checkpoint to resume, or create a new run state."""
    existing = get_state(db, case_id)
    if existing is not None and existing.state_status == "in_progress":
        return existing

    agent_run_id = make_agent_run_id()
    seeded_state = {
        **initial_state,
        "case_id": case_id,
        "agent_run_id": agent_run_id,
        "prompt_version": prompt_version,
    }

    if existing is None:
        state = InvestigationAgentState(
            case_id=case_id,
            agent_run_id=agent_run_id,
            prompt_version=prompt_version,
            state_json=seeded_state,
            step_count=0,
            state_status="in_progress",
        )
        db.add(state)
        try:
            db.commit()
            db.refresh(state)
            return state
        except IntegrityError:
            db.rollback()
            existing = get_state(db, case_id)
            if existing is None:
                raise
            return existing

    existing.agent_run_id = agent_run_id
    existing.prompt_version = prompt_version
    existing.state_json = seeded_state
    existing.step_count = 0
    existing.state_status = "in_progress"
    existing.updated_at = datetime.now(UTC)
    db.commit()
    db.refresh(existing)
    return existing


def save_progress(
    db: Session,
    case_id: str,
    *,
    state: dict[str, Any],
    step_count: int,
) -> None:
    """Persist the latest node output without changing the run status."""
    record = get_state(db, case_id)
    if record is None:
        return
    record.state_json = state
    record.step_count = step_count
    record.updated_at = datetime.now(UTC)
    db.commit()


def mark_status(db: Session, case_id: str, status: str) -> None:
    """Set the checkpoint status (`in_progress`, `completed`, or `failed`)."""
    record = get_state(db, case_id)
    if record is None:
        return
    record.state_status = status
    record.updated_at = datetime.now(UTC)
    db.commit()
