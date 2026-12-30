"""Validated write tool that persists the structured investigation report (FR-05)."""

from __future__ import annotations

from typing import Any

from pydantic import BaseModel, ConfigDict, Field
from sqlalchemy.exc import IntegrityError

from agents.tools.base import (
    Tool,
    ToolExecutionError,
    ToolInputError,
    ToolNotFoundError,
    ToolPermissionError,
)
from agents.tools.context import ToolContext
from app.core.enums import CaseStatus, Role
from app.db.models import InvestigationReport
from app.schemas.report import InvestigationReportSchema
from app.schemas.transaction import ID_PATTERN
from app.services import audit_service, case_service, transaction_service


class CreateInvestigationReportInput(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)

    case_id: str = Field(min_length=1, max_length=64, pattern=ID_PATTERN)
    structured_report: InvestigationReportSchema


class CreateInvestigationReportTool(Tool[CreateInvestigationReportInput]):
    """Validate and idempotently persist a case report, moving it to human review."""

    name = "create_investigation_report"
    input_model = CreateInvestigationReportInput
    allowed_roles = frozenset({Role.INVESTIGATOR, Role.ADMIN})

    def _response(
        self,
        row: InvestigationReport,
        case_status: CaseStatus,
        *,
        created: bool,
    ) -> dict[str, Any]:
        return {
            "report_id": row.id,
            "case_id": row.case_id,
            "agent_run_id": row.agent_run_id,
            "prompt_version": row.prompt_version,
            "status": case_status.value,
            "created": created,
        }

    def run(
        self, payload: CreateInvestigationReportInput, ctx: ToolContext
    ) -> dict[str, Any]:
        if ctx.case_id is not None and payload.case_id != ctx.case_id:
            raise ToolPermissionError("report case is outside the current case scope")
        if not ctx.agent_run_id or not ctx.prompt_version:
            raise ToolExecutionError("agent_run_id and prompt_version are required")

        case = case_service.get_case(ctx.db, payload.case_id)
        if case is None:
            raise ToolNotFoundError(f"case not found: {payload.case_id}")

        report = payload.structured_report
        if report.case_id != case.case_id or report.transaction_id != case.transaction_id:
            raise ToolInputError("report case_id/transaction_id do not match the stored case")

        if ctx.allowed_customer_id is not None:
            transaction = transaction_service.get_transaction(
                ctx.db, case.transaction_id
            )
            if transaction is None:
                raise ToolNotFoundError(f"transaction not found: {case.transaction_id}")
            if transaction.customer_id != ctx.allowed_customer_id:
                raise ToolPermissionError("case is outside the permitted customer scope")

        existing = case_service.get_report_for_run(
            ctx.db, case.case_id, ctx.agent_run_id
        )
        if existing is not None:
            if case.status not in case_service.FINAL_REVIEW_STATUSES:
                case_service.set_case_status(
                    ctx.db, case, CaseStatus.PENDING_HUMAN_REVIEW, commit=True
                )
            return self._response(existing, case.status, created=False)

        row = InvestigationReport(
            case_id=case.case_id,
            agent_run_id=ctx.agent_run_id,
            prompt_version=ctx.prompt_version,
            report_json=report.model_dump(mode="json"),
        )
        ctx.db.add(row)
        if case.status not in case_service.FINAL_REVIEW_STATUSES:
            case.status = CaseStatus.PENDING_HUMAN_REVIEW
        audit_service.record_audit_event(
            ctx.db,
            event_type="report_created",
            actor_type="agent",
            actor_id=ctx.agent_run_id,
            case_id=case.case_id,
            transaction_id=case.transaction_id,
            event_metadata={
                "agent_run_id": ctx.agent_run_id,
                "prompt_version": ctx.prompt_version,
                "report_schema_version": "v1",
                "report_status": report.status.value,
                "finding_count": len(report.findings),
                "policy_reference_count": len(report.policy_references),
            },
        )
        try:
            ctx.db.commit()
            ctx.db.refresh(row)
            ctx.db.refresh(case)
            return self._response(row, case.status, created=True)
        except IntegrityError:
            ctx.db.rollback()
            existing = case_service.get_report_for_run(
                ctx.db, case.case_id, ctx.agent_run_id
            )
            if existing is None:
                raise
            return self._response(existing, case.status, created=False)
