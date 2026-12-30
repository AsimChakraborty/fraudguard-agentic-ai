"""Investigation case lifecycle helpers."""

from __future__ import annotations

import hashlib
from datetime import UTC, datetime

from sqlalchemy import func, select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from app.core.enums import CaseStatus
from app.db.models import InvestigationCase, InvestigationReport
from app.services import audit_service

FINAL_REVIEW_STATUSES: frozenset[CaseStatus] = frozenset(
    {CaseStatus.CONFIRMED_FRAUD, CaseStatus.NOT_FRAUD, CaseStatus.INCONCLUSIVE}
)
REVIEWABLE_STATUS: CaseStatus = CaseStatus.PENDING_HUMAN_REVIEW


class CaseNotReviewableError(Exception):
    """Raised when a review is submitted for a case that is not awaiting review."""


class InvalidReviewOutcomeError(ValueError):
    """Raised when a review outcome is not a permitted final status."""


def make_case_id(transaction_id: str) -> str:
    """Derive a deterministic case identifier from a transaction identifier."""
    digest = hashlib.sha256(transaction_id.encode("utf-8")).hexdigest()
    return f"case_{digest[:16]}"


def get_case(db: Session, case_id: str) -> InvestigationCase | None:
    """Return the case for `case_id`, if one exists."""
    return db.scalar(select(InvestigationCase).where(InvestigationCase.case_id == case_id))


def get_case_by_transaction(db: Session, transaction_id: str) -> InvestigationCase | None:
    """Return the case for `transaction_id`, if one exists."""
    return db.scalar(
        select(InvestigationCase).where(InvestigationCase.transaction_id == transaction_id)
    )


def get_latest_report(db: Session, case_id: str) -> InvestigationReport | None:
    """Return the most recently stored report for a case, if any."""
    return db.scalar(
        select(InvestigationReport)
        .where(InvestigationReport.case_id == case_id)
        .order_by(InvestigationReport.created_at.desc(), InvestigationReport.id.desc())
        .limit(1)
    )


def get_report_for_run(
    db: Session, case_id: str, agent_run_id: str
) -> InvestigationReport | None:
    """Return the report stored for a specific `(case_id, agent_run_id)`."""
    return db.scalar(
        select(InvestigationReport).where(
            InvestigationReport.case_id == case_id,
            InvestigationReport.agent_run_id == agent_run_id,
        )
    )


def list_cases(
    db: Session,
    *,
    status: CaseStatus | None = None,
    limit: int = 50,
    offset: int = 0,
) -> tuple[list[InvestigationCase], int]:
    """Return a bounded, optionally status-filtered case list and total count."""
    filters = [InvestigationCase.status == status] if status is not None else []
    total = db.scalar(select(func.count()).select_from(InvestigationCase).where(*filters))
    rows = db.scalars(
        select(InvestigationCase)
        .where(*filters)
        .order_by(InvestigationCase.created_at.desc(), InvestigationCase.id.desc())
        .limit(limit)
        .offset(offset)
    ).all()
    return list(rows), int(total or 0)


def record_review(
    db: Session,
    case: InvestigationCase,
    *,
    reviewer_id: str,
    outcome: CaseStatus,
    review_notes: str | None = None,
) -> InvestigationCase:
    """Record an authorized human reviewer's final outcome with an audit event."""
    if outcome not in FINAL_REVIEW_STATUSES:
        raise InvalidReviewOutcomeError(f"unsupported review outcome: {outcome}")
    if case.status is not REVIEWABLE_STATUS:
        raise CaseNotReviewableError(
            f"case {case.case_id} is {case.status.value}, not pending_human_review"
        )
    notes = review_notes.strip()[:2000] if review_notes else None
    case.status = outcome
    case.assigned_reviewer_id = reviewer_id
    case.reviewed_at = datetime.now(UTC)
    case.review_notes = notes or None
    audit_service.record_audit_event(
        db,
        event_type="review_recorded",
        actor_type="human",
        actor_id=reviewer_id,
        case_id=case.case_id,
        transaction_id=case.transaction_id,
        event_metadata={
            "outcome": outcome.value,
            "previous_status": REVIEWABLE_STATUS.value,
            "notes_present": bool(notes),
        },
    )
    db.commit()
    db.refresh(case)
    return case


def set_case_status(
    db: Session, case: InvestigationCase, status: CaseStatus, *, commit: bool = True
) -> InvestigationCase:
    """Update a case status, optionally committing immediately."""
    case.status = status
    if commit:
        db.commit()
        db.refresh(case)
    return case


def get_or_create_investigation_case(
    db: Session, transaction_id: str
) -> tuple[InvestigationCase, bool]:
    """Idempotently create the pending investigation case for a transaction.

    Returns `(case, created)`. Safe under duplicate delivery: the unique
    transaction constraint and deterministic case ID prevent duplicates.
    """
    existing = get_case_by_transaction(db, transaction_id)
    if existing is not None:
        return existing, False

    case = InvestigationCase(
        case_id=make_case_id(transaction_id),
        transaction_id=transaction_id,
        status=CaseStatus.PENDING_INVESTIGATION,
    )
    db.add(case)
    try:
        db.commit()
    except IntegrityError:
        db.rollback()
        existing = get_case_by_transaction(db, transaction_id)
        if existing is None:
            raise
        return existing, False
    db.refresh(case)
    return case, True
