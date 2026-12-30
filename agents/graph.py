"""LangGraph investigation flow: load -> evidence -> analyze -> report."""

from __future__ import annotations

import time
from collections.abc import Callable
from datetime import UTC, datetime
from typing import Any, cast

from langgraph.graph import END, START, StateGraph
from pydantic import ValidationError
from sqlalchemy.orm import Session

from agents.errors import (
    AgentStepLimitError,
    AgentTimeoutError,
    LLMInvalidOutputError,
    PermanentInvestigationError,
    ReportValidationError,
)
from agents.llm import LLMClient
from agents.prompts import PROMPT_VERSION, build_analysis_messages
from agents.schemas import LLMAnalysis
from agents.state import InvestigationState
from agents.tools import (
    CompareTransactionBehaviorTool,
    CreateInvestigationReportTool,
    GetCustomerAggregatesTool,
    GetCustomerHistoryTool,
    GetTransactionTool,
    PolicyRetriever,
    SearchFraudPoliciesTool,
    Tool,
    ToolContext,
    ToolError,
    execute_tool,
)
from app.core.enums import CaseStatus, Role
from app.core.security import Principal
from app.schemas.report import (
    Finding,
    Hypothesis,
    InvestigationReportSchema,
    ModelOutput,
    ModelSummary,
    ObservedFact,
    PolicyReference,
)
from app.services import agent_state_service, audit_service, case_service, transaction_service

MANDATORY_LIMITATION = (
    "This is an automated preliminary investigation, not a final fraud determination."
)


def _iso(value: datetime | None) -> str | None:
    if value is None:
        return None
    if value.tzinfo is None:
        value = value.replace(tzinfo=UTC)
    return value.astimezone(UTC).isoformat()


def _validation_summary(exc: ValidationError, limit: int = 5) -> str:
    errors = exc.errors(include_url=False, include_input=False)
    parts = []
    for error in errors[:limit]:
        location = ".".join(str(part) for part in error.get("loc", ())) or "root"
        parts.append(f"{location}: {error.get('msg', 'invalid')}")
    if len(errors) > limit:
        parts.append(f"... and {len(errors) - limit} more")
    return "; ".join(parts) or "invalid"


def _serialize_case(case: Any) -> dict[str, Any]:
    return {
        "case_id": case.case_id,
        "transaction_id": case.transaction_id,
        "status": case.status.value,
    }


def _serialize_prediction(prediction: Any) -> dict[str, Any]:
    return {
        "model_name": prediction.model_name,
        "model_version": prediction.model_version,
        "risk_score": float(prediction.risk_score),
        "threshold_version": prediction.threshold_version,
        "prediction_status": prediction.prediction_status.value,
        "scored_at": _iso(prediction.scored_at),
    }


def _serialize_transaction(transaction: Any) -> dict[str, Any]:
    return {
        "transaction_id": transaction.transaction_id,
        "customer_id": transaction.customer_id,
        "amount": float(transaction.amount),
        "currency": transaction.currency,
        "transaction_timestamp": _iso(transaction.transaction_timestamp),
        "merchant_id": transaction.merchant_id,
        "merchant_category": transaction.merchant_category,
        "payment_channel": transaction.payment_channel,
        "country": transaction.country,
        "device_id": transaction.device_id,
    }


def _call_tool(
    tool: Tool[Any],
    payload: dict[str, Any],
    ctx: ToolContext,
    tool_calls: list[dict[str, Any]],
    errors: list[str],
) -> dict[str, Any] | None:
    timestamp = datetime.now(UTC).isoformat()
    try:
        result = execute_tool(tool, payload, ctx)
    except ToolError as exc:
        message = f"{tool.name}: {exc}"[:300]
        tool_calls.append(
            {
                "tool": tool.name,
                "status": "error",
                "error": message,
                "timestamp": timestamp,
            }
        )
        errors.append(message)
        return None
    tool_calls.append({"tool": tool.name, "status": "ok", "timestamp": timestamp})
    return result


def _collect_evidence_ids(
    transaction: dict[str, Any], evidence: dict[str, Any]
) -> list[str]:
    refs: list[str] = [str(transaction["transaction_id"])]
    history = evidence.get("customer_history")
    if isinstance(history, dict):
        if history.get("evidence_ref"):
            refs.append(str(history["evidence_ref"]))
        for item in history.get("transactions", []) or []:
            if isinstance(item, dict) and item.get("transaction_id"):
                refs.append(str(item["transaction_id"]))
    for key in ("customer_aggregates", "behavior_comparison"):
        result = evidence.get(key)
        if isinstance(result, dict) and result.get("evidence_ref"):
            refs.append(str(result["evidence_ref"]))
    policy_search = evidence.get("policy_search")
    if isinstance(policy_search, dict):
        for passage in policy_search.get("passages", []) or []:
            if isinstance(passage, dict) and passage.get("evidence_ref"):
                refs.append(str(passage["evidence_ref"]))
    return list(dict.fromkeys(refs))


def _policy_query(transaction: dict[str, Any]) -> str:
    query = (
        "fraud investigation unusual transaction activity "
        f"category {transaction.get('merchant_category')} "
        f"channel {transaction.get('payment_channel')} "
        f"country {transaction.get('country')} "
        f"amount {transaction.get('amount')}"
    )
    return query[:500]


def _ground_facts(
    facts: list[Any], allowed: set[str], *, require_evidence: bool = True
) -> tuple[list[Any], int]:
    kept: list[Any] = []
    dropped = 0
    for fact in facts:
        valid_refs = [ref for ref in fact.evidence if ref in allowed]
        if fact.evidence:
            if not valid_refs:
                dropped += 1
                continue
            if len(valid_refs) != len(fact.evidence):
                dropped += 1
        elif require_evidence:
            dropped += 1
            continue
        kept.append(fact.model_copy(update={"evidence": valid_refs}))
    return kept, dropped


def _ground_policy_references(
    references: list[PolicyReference], passages: list[dict[str, Any]]
) -> tuple[list[PolicyReference], int]:
    kept: list[PolicyReference] = []
    dropped = 0
    for reference in references:
        match = None
        for passage in passages:
            if passage.get("document_id") != reference.document_id:
                continue
            passage_section = passage.get("section")
            if reference.section is not None and passage_section != reference.section:
                continue
            match = passage
            break
        if match is None:
            dropped += 1
            continue
        kept.append(
            PolicyReference(
                document_id=str(match["document_id"]),
                section=reference.section or match.get("section"),
                page=reference.page or match.get("page"),
            )
        )
    return kept, dropped


def _bounded_strings(values: list[str], limit: int = 50) -> list[str]:
    cleaned = [str(value).strip()[:2000] for value in values if str(value).strip()]
    return list(dict.fromkeys(cleaned))[:limit]


def build_investigation_graph(
    *,
    db: Session,
    llm: LLMClient,
    policy_retriever: PolicyRetriever | None,
    deadline: float,
    max_steps: int,
    tool_timeout_seconds: float,
    history_limit: int,
) -> Any:
    """Compile the investigation StateGraph with checkpointing node wrappers."""
    steps = 0

    def _base_context(state: InvestigationState) -> ToolContext:
        transaction = state["transaction"]
        reference = transaction.get("transaction_timestamp")
        reference_timestamp = (
            datetime.fromisoformat(str(reference).replace("Z", "+00:00"))
            if reference
            else None
        )
        return ToolContext(
            db=db,
            principal=Principal(
                subject=f"agent:{state['agent_run_id']}", role=Role.INVESTIGATOR
            ),
            case_id=state["case_id"],
            allowed_customer_id=transaction.get("customer_id"),
            reference_timestamp=reference_timestamp,
            excluded_transaction_id=transaction.get("transaction_id"),
            agent_run_id=state["agent_run_id"],
            prompt_version=state["prompt_version"],
            policy_retriever=policy_retriever,
            max_results=history_limit,
            timeout_seconds=tool_timeout_seconds,
        )

    def load_case(state: InvestigationState) -> dict[str, Any]:
        case = case_service.get_case(db, state["case_id"])
        if case is None:
            raise PermanentInvestigationError(f"case not found: {state['case_id']}")
        transaction = transaction_service.get_transaction(db, case.transaction_id)
        if transaction is None:
            raise PermanentInvestigationError(
                f"transaction not found: {case.transaction_id}"
            )
        prediction = transaction_service.get_prediction(db, case.transaction_id)
        if prediction is None:
            raise PermanentInvestigationError(
                f"prediction not found for transaction: {case.transaction_id}"
            )
        return {
            "transaction_id": case.transaction_id,
            "case": _serialize_case(case),
            "transaction": _serialize_transaction(transaction),
            "prediction": _serialize_prediction(prediction),
        }

    def gather_evidence(state: InvestigationState) -> dict[str, Any]:
        if state.get("evidence"):
            return {}
        transaction = state["transaction"]
        ctx = _base_context(state)
        tool_calls: list[dict[str, Any]] = []
        errors: list[str] = list(state.get("errors", []))
        evidence: dict[str, Any] = {}

        transaction_result = _call_tool(
            GetTransactionTool(),
            {"transaction_id": state["transaction_id"]},
            ctx,
            tool_calls,
            errors,
        )
        if transaction_result is not None:
            evidence["transaction"] = transaction_result

        history = _call_tool(
            GetCustomerHistoryTool(),
            {
                "customer_id": transaction["customer_id"],
                "time_window_hours": 720,
                "limit": history_limit,
            },
            ctx,
            tool_calls,
            errors,
        )
        if history is not None:
            evidence["customer_history"] = history

        aggregates = _call_tool(
            GetCustomerAggregatesTool(),
            {"customer_id": transaction["customer_id"]},
            ctx,
            tool_calls,
            errors,
        )
        if aggregates is not None:
            evidence["customer_aggregates"] = aggregates

        comparison = _call_tool(
            CompareTransactionBehaviorTool(),
            {"transaction_id": state["transaction_id"]},
            ctx,
            tool_calls,
            errors,
        )
        if comparison is not None:
            evidence["behavior_comparison"] = comparison

        policy_search = _call_tool(
            SearchFraudPoliciesTool(),
            {"query": _policy_query(transaction), "top_k": 5},
            ctx,
            tool_calls,
            errors,
        )
        if policy_search is not None:
            evidence["policy_search"] = policy_search

        evidence_ids = _collect_evidence_ids(transaction, evidence)
        policy_search_evidence = evidence.get("policy_search")
        retrieved_document_ids: list[str] = []
        if isinstance(policy_search_evidence, dict):
            for passage in policy_search_evidence.get("passages", []) or []:
                if isinstance(passage, dict) and passage.get("document_id"):
                    retrieved_document_ids.append(str(passage["document_id"]))
        retrieved_document_ids = list(dict.fromkeys(retrieved_document_ids))[:20]
        for call in tool_calls:
            metadata: dict[str, Any] = {
                "tool": call["tool"],
                "status": call["status"],
                "timestamp": call.get("timestamp"),
            }
            if call.get("error"):
                metadata["error"] = str(call["error"])[:300]
            if call["tool"] == SearchFraudPoliciesTool.name:
                metadata["retrieved_document_ids"] = retrieved_document_ids
            audit_service.record_audit_event(
                db,
                event_type="agent_tool_call",
                actor_type="agent",
                actor_id=state["agent_run_id"],
                case_id=state["case_id"],
                transaction_id=state["transaction_id"],
                event_metadata=metadata,
            )

        missing = list(state.get("missing_evidence", []))
        for error in errors:
            if error not in missing:
                missing.append(error)
        return {
            "evidence": evidence,
            "evidence_ids": evidence_ids,
            "tool_calls": tool_calls,
            "errors": errors,
            "missing_evidence": missing,
        }

    def analyze(state: InvestigationState) -> dict[str, Any]:
        if state.get("analysis"):
            return {}
        system, user = build_analysis_messages(
            case=state.get("case", {}),
            transaction=state.get("transaction", {}),
            prediction=state.get("prediction", {}),
            evidence=state.get("evidence", {}),
            evidence_ids=state.get("evidence_ids", []),
            tool_errors=list(state.get("errors", [])),
        )
        raw = llm.complete_json(system=system, user=user)
        try:
            analysis = LLMAnalysis.model_validate(raw)
        except ValidationError as exc:
            raise LLMInvalidOutputError(
                f"LLM analysis failed schema validation: {_validation_summary(exc)}"
            ) from exc
        return {"analysis": analysis.model_dump(mode="json")}

    def draft_report(state: InvestigationState) -> dict[str, Any]:
        if state.get("draft_report"):
            return {}
        try:
            analysis = LLMAnalysis.model_validate(state.get("analysis", {}))
        except ValidationError as exc:
            raise LLMInvalidOutputError(
                f"stored analysis is invalid: {_validation_summary(exc)}"
            ) from exc

        transaction = state["transaction"]
        prediction = state["prediction"]
        evidence = state.get("evidence", {})
        allowed = set(state.get("evidence_ids", []))
        limitations: list[str] = list(analysis.limitations)
        missing: list[str] = [*state.get("missing_evidence", []), *analysis.missing_evidence]

        facts, dropped_facts = _ground_facts(analysis.observed_facts, allowed)
        findings, dropped_findings = _ground_facts(analysis.findings, allowed)
        hypotheses, dropped_hypotheses = _ground_facts(
            analysis.hypotheses, allowed, require_evidence=False
        )
        if dropped_facts or dropped_findings or dropped_hypotheses:
            limitations.append(
                "Dropped "
                f"{dropped_facts + dropped_findings + dropped_hypotheses} ungrounded "
                "analysis item(s) that cited evidence not present in the gathered data."
            )

        policy_search = evidence.get("policy_search")
        passages: list[dict[str, Any]] = []
        if isinstance(policy_search, dict):
            passages = [
                passage
                for passage in policy_search.get("passages", []) or []
                if isinstance(passage, dict)
            ]
            if not policy_search.get("available", False) and policy_search.get("note"):
                missing.append(str(policy_search["note"]))
        policy_refs, dropped_refs = _ground_policy_references(
            analysis.policy_references, passages
        )
        if dropped_refs:
            limitations.append(
                f"Dropped {dropped_refs} policy reference(s) that did not resolve "
                "to retrieved passages."
            )

        normalized_analysis = LLMAnalysis.model_validate(analysis.model_dump()).model_copy(
            update={"observed_facts": facts, "findings": findings, "hypotheses": hypotheses}
        )

        deterministic_fact = ObservedFact(
            statement=(
                f"Transaction {transaction['transaction_id']} for customer "
                f"{transaction['customer_id']} has amount {transaction['amount']} "
                f"{transaction['currency']} at merchant {transaction['merchant_id']} "
                f"({transaction['merchant_category']}) via {transaction['payment_channel']} "
                f"from {transaction['country']} on device {transaction['device_id']} at "
                f"{transaction['transaction_timestamp']}."
            ),
            evidence=[str(transaction["transaction_id"])],
        )
        observed_facts = [deterministic_fact] + [
            ObservedFact(statement=item.statement, evidence=item.evidence)
            for item in normalized_analysis.observed_facts
        ]
        report_findings = [
            Finding(type=item.type, statement=item.statement, evidence=item.evidence)
            for item in normalized_analysis.findings
        ]
        report_hypotheses = [
            Hypothesis(
                statement=item.statement,
                rationale=item.rationale,
                evidence=item.evidence,
            )
            for item in normalized_analysis.hypotheses
        ]

        if MANDATORY_LIMITATION not in limitations:
            limitations.append(MANDATORY_LIMITATION)
        limitations = _bounded_strings(limitations)
        missing = _bounded_strings(missing)

        recommendation = (analysis.recommendation or "Human review required").strip()[:500]
        if not recommendation:
            recommendation = "Human review required"

        model_output = ModelOutput(
            name=str(prediction["model_name"]),
            version=str(prediction["model_version"]),
            risk_score=float(prediction["risk_score"]),
            threshold_version=str(prediction["threshold_version"]),
            scored_at=datetime.fromisoformat(str(prediction["scored_at"]).replace("Z", "+00:00")),
        )
        draft = {
            "case_id": state["case_id"],
            "transaction_id": state["transaction_id"],
            "model": ModelSummary(
                name=model_output.name,
                version=model_output.version,
                risk_score=model_output.risk_score,
            ).model_dump(mode="json"),
            "model_outputs": [model_output.model_dump(mode="json")],
            "observed_facts": [fact.model_dump(mode="json") for fact in observed_facts],
            "findings": [finding.model_dump(mode="json") for finding in report_findings],
            "hypotheses": [item.model_dump(mode="json") for item in report_hypotheses],
            "policy_references": [ref.model_dump(mode="json") for ref in policy_refs],
            "limitations": limitations,
            "missing_evidence": missing,
            "recommendation": recommendation,
            "status": CaseStatus.PENDING_HUMAN_REVIEW.value,
        }
        return {"draft_report": draft}

    def validate_report(state: InvestigationState) -> dict[str, Any]:
        if state.get("report"):
            return {}
        try:
            report = InvestigationReportSchema.model_validate(state["draft_report"])
        except ValidationError as exc:
            raise ReportValidationError(
                f"report schema validation failed: {_validation_summary(exc)}"
            ) from exc
        return {"report": report.model_dump(mode="json")}

    def persist_report(state: InvestigationState) -> dict[str, Any]:
        if state.get("persisted"):
            return {}
        ctx = _base_context(state)
        result = execute_tool(
            CreateInvestigationReportTool(),
            {"case_id": state["case_id"], "structured_report": state["report"]},
            ctx,
        )
        agent_state_service.mark_status(db, state["case_id"], "completed")
        return {"persisted": result}

    nodes: list[tuple[str, Callable[[InvestigationState], dict[str, Any]]]] = [
        ("load_case", load_case),
        ("gather_evidence", gather_evidence),
        ("analyze", analyze),
        ("draft_report", draft_report),
        ("validate_report", validate_report),
        ("persist_report", persist_report),
    ]

    builder = StateGraph(InvestigationState)
    for name, fn in nodes:

        def _wrapped(
            state: InvestigationState,
            _fn: Callable[[InvestigationState], dict[str, Any]] = fn,
        ) -> InvestigationState:
            nonlocal steps
            if time.monotonic() > deadline:
                raise AgentTimeoutError("investigation exceeded its time budget")
            if steps >= max_steps:
                raise AgentStepLimitError(f"investigation exceeded {max_steps} steps")
            update = _fn(state)
            merged: dict[str, Any] = {**state, **update} if update else dict(state)
            steps += 1
            merged["step_count"] = steps
            agent_state_service.save_progress(
                db, merged["case_id"], state=merged, step_count=steps
            )
            return cast(InvestigationState, merged)

        builder.add_node(name, _wrapped)

    builder.add_edge(START, "load_case")
    builder.add_edge("load_case", "gather_evidence")
    builder.add_edge("gather_evidence", "analyze")
    builder.add_edge("analyze", "draft_report")
    builder.add_edge("draft_report", "validate_report")
    builder.add_edge("validate_report", "persist_report")
    builder.add_edge("persist_report", END)
    return builder.compile()


def run_investigation_graph(
    db: Session,
    *,
    case_id: str,
    llm: LLMClient,
    policy_retriever: PolicyRetriever | None = None,
    max_steps: int = 12,
    timeout_seconds: float = 60.0,
    tool_timeout_seconds: float = 5.0,
    history_limit: int = 25,
) -> InvestigationState:
    """Run or resume the investigation graph for a case, checkpointing each node."""
    if max_steps < 1:
        raise ValueError("max_steps must be at least 1")
    record = agent_state_service.start_or_resume(
        db,
        case_id,
        prompt_version=PROMPT_VERSION,
        initial_state={"case_id": case_id, "errors": [], "missing_evidence": []},
    )
    state: InvestigationState = cast(InvestigationState, dict(record.state_json))
    state["case_id"] = case_id
    state["agent_run_id"] = record.agent_run_id
    state["prompt_version"] = record.prompt_version
    state["errors"] = list(state.get("errors", []))
    state["missing_evidence"] = list(state.get("missing_evidence", []))
    state["step_count"] = 0

    deadline = time.monotonic() + max(0.1, timeout_seconds)
    graph = build_investigation_graph(
        db=db,
        llm=llm,
        policy_retriever=policy_retriever,
        deadline=deadline,
        max_steps=max_steps,
        tool_timeout_seconds=tool_timeout_seconds,
        history_limit=history_limit,
    )
    result = graph.invoke(state, config={"recursion_limit": max_steps + 5})
    return cast(InvestigationState, result)
