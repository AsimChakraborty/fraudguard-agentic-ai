"""Audit-event recording helpers (FR-08)."""

from __future__ import annotations

from typing import Any

from sqlalchemy.orm import Session

from app.db.models import AuditEvent


def record_audit_event(
    db: Session,
    *,
    event_type: str,
    actor_type: str,
    actor_id: str | None = None,
    case_id: str | None = None,
    transaction_id: str | None = None,
    event_metadata: dict[str, Any] | None = None,
    commit: bool = False,
) -> AuditEvent:
    """Add an audit event to the session; optionally commit it immediately."""
    event = AuditEvent(
        case_id=case_id,
        transaction_id=transaction_id,
        actor_type=actor_type,
        actor_id=actor_id,
        event_type=event_type,
        event_metadata=event_metadata,
    )
    db.add(event)
    if commit:
        db.commit()
        db.refresh(event)
    else:
        db.flush()
    return event
