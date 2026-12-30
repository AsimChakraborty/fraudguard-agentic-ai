"""Human review and case read API routes (FR-07, spec §11)."""

from __future__ import annotations

from typing import Annotated

from fastapi import APIRouter, Depends, HTTPException, Query, status

from app.api.dependencies import DbSession, require_roles
from app.core.enums import CaseStatus, Role
from app.core.security import Principal
from app.schemas.case import (
    CaseListResponse,
    CaseRead,
    CaseReviewRequest,
    ReportRead,
)
from app.services import case_service
from app.services.case_service import CaseNotReviewableError

router = APIRouter(prefix="/cases", tags=["cases"])

_READ_ROLES = (Role.INVESTIGATOR, Role.AUDITOR, Role.ADMIN)
_REVIEW_ROLES = (Role.INVESTIGATOR,)

ReadPrincipal = Annotated[Principal, Depends(require_roles(*_READ_ROLES))]
ReviewPrincipal = Annotated[Principal, Depends(require_roles(*_REVIEW_ROLES))]


@router.get("", response_model=CaseListResponse)
def list_cases(
    _principal: ReadPrincipal,
    db: DbSession,
    status_filter: Annotated[CaseStatus | None, Query(alias="status")] = None,
    limit: Annotated[int, Query(ge=1, le=100)] = 50,
    offset: Annotated[int, Query(ge=0)] = 0,
) -> CaseListResponse:
    """List investigation cases newest first, optionally filtered by status."""
    rows, total = case_service.list_cases(
        db, status=status_filter, limit=limit, offset=offset
    )
    return CaseListResponse(
        items=[CaseRead.model_validate(row) for row in rows],
        total=total,
        limit=limit,
        offset=offset,
    )


@router.get("/{case_id}", response_model=CaseRead)
def read_case(
    case_id: str,
    _principal: ReadPrincipal,
    db: DbSession,
) -> CaseRead:
    """Return case details by case identifier."""
    case = case_service.get_case(db, case_id)
    if case is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="case not found")
    return CaseRead.model_validate(case)


@router.get("/{case_id}/report", response_model=ReportRead)
def read_case_report(
    case_id: str,
    _principal: ReadPrincipal,
    db: DbSession,
) -> ReportRead:
    """Return the latest stored agent report for a case."""
    case = case_service.get_case(db, case_id)
    if case is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="case not found")
    report = case_service.get_latest_report(db, case_id)
    if report is None:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="investigation report not available yet",
        )
    return ReportRead.model_validate(report)


@router.post("/{case_id}/review", response_model=CaseRead)
def review_case(
    case_id: str,
    payload: CaseReviewRequest,
    principal: ReviewPrincipal,
    db: DbSession,
) -> CaseRead:
    """Record a human reviewer's final case outcome (investigators only)."""
    case = case_service.get_case(db, case_id)
    if case is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="case not found")
    try:
        updated = case_service.record_review(
            db,
            case,
            reviewer_id=principal.subject,
            outcome=CaseStatus(payload.outcome),
            review_notes=payload.review_notes,
        )
    except CaseNotReviewableError as exc:
        raise HTTPException(status_code=status.HTTP_409_CONFLICT, detail=str(exc)) from exc
    return CaseRead.model_validate(updated)
