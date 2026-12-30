"""Transaction API routes (FR-01)."""

from __future__ import annotations

import uuid
from typing import Annotated

from fastapi import APIRouter, Depends, Header, HTTPException, Response, status

from app.api.dependencies import DbSession, PublisherDep, require_roles
from app.core.enums import Role
from app.core.logging import get_logger
from app.core.security import Principal
from app.schemas.transaction import (
    PredictionRead,
    TransactionCreate,
    TransactionRead,
    TransactionSubmitResponse,
)
from app.services import audit_service, transaction_service
from app.services.transaction_service import DuplicateTransactionConflictError

logger = get_logger(__name__)

router = APIRouter(prefix="/transactions", tags=["transactions"])

_READ_ROLES = (Role.API_CLIENT, Role.INVESTIGATOR, Role.AUDITOR, Role.ADMIN)
_SUBMIT_ROLES = (Role.API_CLIENT, Role.ADMIN)

SubmitPrincipal = Annotated[Principal, Depends(require_roles(*_SUBMIT_ROLES))]
ReadPrincipal = Annotated[Principal, Depends(require_roles(*_READ_ROLES))]


@router.post(
    "",
    response_model=TransactionSubmitResponse,
    status_code=status.HTTP_201_CREATED,
    responses={
        200: {"description": "Identical duplicate submission (idempotent retry)"},
        409: {"description": "transaction_id already exists with different data"},
        503: {"description": "Transaction stored but the scoring queue is unavailable"},
    },
)
def submit_transaction(
    payload: TransactionCreate,
    response: Response,
    principal: SubmitPrincipal,
    db: DbSession,
    publisher: PublisherDep,
    correlation_id: Annotated[str | None, Header(alias="X-Correlation-ID")] = None,
) -> TransactionSubmitResponse:
    """Submit a transaction, persist it, and enqueue a scoring job after commit."""
    try:
        result = transaction_service.submit_transaction(db, payload)
    except DuplicateTransactionConflictError as exc:
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail="transaction_id already exists with different data",
        ) from exc

    resolved_correlation_id = correlation_id or str(uuid.uuid4())
    if result.created:
        audit_service.record_audit_event(
            db,
            event_type="transaction_received",
            actor_type="api_client",
            actor_id=principal.subject,
            transaction_id=payload.transaction_id,
            event_metadata={
                "correlation_id": resolved_correlation_id,
                "merchant_category": payload.merchant_category,
                "payment_channel": payload.payment_channel.value,
                "country": payload.country,
            },
            commit=True,
        )
    try:
        publisher.publish_scoring_job(
            transaction_id=payload.transaction_id, correlation_id=resolved_correlation_id
        )
    except Exception as exc:
        logger.error(
            "scoring job publish failed after transaction commit",
            extra={
                "transaction_id": payload.transaction_id,
                "correlation_id": resolved_correlation_id,
                "error": type(exc).__name__,
            },
        )
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail="transaction stored but scoring queue unavailable; retry submission",
            headers={"X-Correlation-ID": resolved_correlation_id},
        ) from exc

    response.headers["X-Correlation-ID"] = resolved_correlation_id
    if not result.created:
        response.status_code = status.HTTP_200_OK
        return TransactionSubmitResponse(
            transaction_id=payload.transaction_id,
            status="duplicate",
            message="Duplicate transaction ignored; original record returned",
        )
    return TransactionSubmitResponse(
        transaction_id=payload.transaction_id,
        status="accepted",
        message="Transaction stored for fraud scoring",
    )


@router.get("/{transaction_id}", response_model=TransactionRead)
def read_transaction(
    transaction_id: str,
    _principal: ReadPrincipal,
    db: DbSession,
) -> TransactionRead:
    """Return a stored transaction by its identifier."""
    transaction = transaction_service.get_transaction(db, transaction_id)
    if transaction is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="transaction not found")
    return TransactionRead.model_validate(transaction)


@router.get("/{transaction_id}/prediction", response_model=PredictionRead)
def read_prediction(
    transaction_id: str,
    _principal: ReadPrincipal,
    db: DbSession,
) -> PredictionRead:
    """Return the stored fraud score for a transaction."""
    if transaction_service.get_transaction(db, transaction_id) is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="transaction not found")
    prediction = transaction_service.get_prediction(db, transaction_id)
    if prediction is None:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND, detail="prediction not available yet"
        )
    return PredictionRead.model_validate(prediction)
