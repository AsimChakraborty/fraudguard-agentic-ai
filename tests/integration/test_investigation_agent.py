from __future__ import annotations

import time
from dataclasses import dataclass, field
from datetime import UTC, datetime
from decimal import Decimal
from types import SimpleNamespace

import pytest

from agents.errors import (
    AgentStepLimitError,
    AgentTimeoutError,
    LLMUnavailableError,
)
from agents.graph import run_investigation_graph
from agents.tools import (
    CompareTransactionBehaviorTool,
    CreateInvestigationReportTool,
    GetCustomerAggregatesTool,
    GetCustomerHistoryTool,
    GetTransactionTool,
    SearchFraudPoliciesTool,
    ToolContext,
    ToolExecutionError,
    ToolInputError,
    ToolNotFoundError,
    ToolPermissionError,
    execute_tool,
    policy_evidence_ref,
)
from agents.tools.policies import PolicyPassage
from app.core.enums import CaseStatus, PredictionStatus, Role
from app.core.security import Principal
from app.db.models import (
    AuditEvent,
    InvestigationAgentState,
    InvestigationReport,
    Prediction,
)
from app.messaging.messages import build_investigation_job, build_scoring_job
from app.messaging.queues import ATTEMPT_HEADER, RETRY_EXCHANGE
from app.schemas.report import InvestigationReportSchema
from app.schemas.transaction import TransactionCreate
from app.services import agent_state_service, case_service, transaction_service
from workers.investigation_worker import (
    handle_investigation_delivery,
    process_investigation_job,
)

TARGET = {
    "transaction_id": "txn_demo_1001",
    "customer_id": "customer_demo_101",
    "amount": "4500.00",
    "currency": "USD",
    "transaction_timestamp": "2026-12-24T08:00:00Z",
    "merchant_id": "merchant_demo_22",
    "merchant_category": "electronics",
    "payment_channel": "online",
    "country": "US",
    "device_id": "device_demo_77",
}

BASELINES = [
    {
        "transaction_id": "txn_hist_001",
        "amount": "10.00",
        "transaction_timestamp": "2026-12-20T08:00:00Z",
        "merchant_id": "merchant_hist_1",
        "merchant_category": "groceries",
        "payment_channel": "pos",
        "country": "CA",
        "device_id": "device_hist_1",
    },
    {
        "transaction_id": "txn_hist_002",
        "amount": "20.00",
        "transaction_timestamp": "2026-12-22T08:00:00Z",
        "merchant_id": "merchant_hist_2",
        "merchant_category": "groceries",
        "payment_channel": "pos",
        "country": "CA",
        "device_id": "device_hist_2",
    },
    {
        "transaction_id": "txn_hist_003",
        "amount": "30.00",
        "transaction_timestamp": "2026-12-23T08:00:00Z",
        "merchant_id": "merchant_hist_3",
        "merchant_category": "groceries",
        "payment_channel": "pos",
        "country": "CA",
        "device_id": "device_hist_3",
    },
]


def _submit(db, payload: dict) -> None:
    transaction_service.submit_transaction(db, TransactionCreate.model_validate(payload))


def _seed_case(
    db,
    *,
    with_history: bool = True,
    target_overrides: dict | None = None,
) -> tuple[str, str]:
    target = {**TARGET, **(target_overrides or {})}
    _submit(db, target)
    if with_history:
        for baseline in BASELINES:
            _submit(db, {**target, **baseline})
    prediction = _add_prediction(db, target["transaction_id"])
    case, _ = case_service.get_or_create_investigation_case(db, target["transaction_id"])
    return case.case_id, prediction.transaction_id


def _add_prediction(db, transaction_id: str):
    row = Prediction(
        transaction_id=transaction_id,
        model_name="LightGBM",
        model_version="1.0",
        risk_score=Decimal("0.94000"),
        threshold_version="v1",
        prediction_status=PredictionStatus.SCORED,
        scored_at=datetime(2026, 12, 24, 8, 0, 5, tzinfo=UTC),
    )
    db.add(row)
    db.commit()
    return row


def _ctx(
    db,
    *,
    role: Role = Role.INVESTIGATOR,
    case_id: str | None = None,
    allowed_customer_id: str | None = "customer_demo_101",
    reference_timestamp: datetime | None = datetime(2026, 12, 24, 8, 0, tzinfo=UTC),
    excluded_transaction_id: str | None = "txn_demo_1001",
    agent_run_id: str | None = None,
    prompt_version: str | None = None,
    retriever=None,
    max_results: int = 25,
    timeout_seconds: float = 5.0,
) -> ToolContext:
    return ToolContext(
        db=db,
        principal=Principal(subject="agent:test", role=role),
        case_id=case_id,
        allowed_customer_id=allowed_customer_id,
        reference_timestamp=reference_timestamp,
        excluded_transaction_id=excluded_transaction_id,
        agent_run_id=agent_run_id,
        prompt_version=prompt_version,
        policy_retriever=retriever,
        max_results=max_results,
        timeout_seconds=timeout_seconds,
    )


def _report_payload(case_id: str, transaction_id: str, **overrides) -> dict:
    payload = {
        "case_id": case_id,
        "transaction_id": transaction_id,
        "model": {"name": "LightGBM", "version": "1.0", "risk_score": 0.94},
        "model_outputs": [
            {
                "name": "LightGBM",
                "version": "1.0",
                "risk_score": 0.94,
                "threshold_version": "v1",
                "scored_at": "2026-12-24T08:00:05Z",
            }
        ],
        "observed_facts": [
            {
                "statement": "Target amount is 4500 USD.",
                "evidence": [transaction_id],
            }
        ],
        "findings": [
            {
                "type": "behavioral_deviation",
                "statement": "Target amount exceeds historical maximum.",
                "evidence": [transaction_id, f"comparison:{transaction_id}"],
            }
        ],
        "hypotheses": [
            {
                "statement": "Possible account takeover.",
                "rationale": "New device and amount spike.",
                "evidence": [f"comparison:{transaction_id}"],
            }
        ],
        "policy_references": [],
        "limitations": ["Synthetic data only."],
        "missing_evidence": ["No customer contact record."],
        "recommendation": "Human review required",
        "status": "pending_human_review",
    }
    payload.update(overrides)
    return payload


def _llm_response(tx_id: str = "txn_demo_1001", **overrides) -> dict:
    response = {
        "observed_facts": [
            {
                "statement": "Target amount is far above prior history.",
                "evidence": [tx_id, "txn_hist_001"],
            }
        ],
        "findings": [
            {
                "type": "behavioral_deviation",
                "statement": "Target amount exceeds the historical maximum.",
                "evidence": [tx_id, f"comparison:{tx_id}"],
            }
        ],
        "hypotheses": [
            {
                "statement": "Possible card testing or account takeover.",
                "rationale": "New device, country, and category with amount spike.",
                "evidence": [f"comparison:{tx_id}"],
            }
        ],
        "limitations": ["Synthetic data only."],
        "missing_evidence": ["No customer contact record."],
        "recommendation": "Human review required",
        "policy_references": [],
    }
    response.update(overrides)
    return response


class ScriptedLLM:
    def __init__(self, script):
        self._script = list(script)
        self.calls: list[tuple[str, str]] = []

    def complete_json(self, *, system: str, user: str) -> dict:
        self.calls.append((system, user))
        item = self._script.pop(0)
        if isinstance(item, BaseException):
            raise item
        return dict(item)


class SlowLLM(ScriptedLLM):
    def __init__(self, delay: float, response: dict):
        super().__init__([response])
        self._delay = delay

    def complete_json(self, *, system: str, user: str) -> dict:
        time.sleep(self._delay)
        return super().complete_json(system=system, user=user)


class StaticPolicyRetriever:
    available = True

    def __init__(self, passages: list[PolicyPassage]):
        self._passages = passages
        self.queries: list[str] = []

    def search(self, query: str, *, top_k: int) -> list[PolicyPassage]:
        self.queries.append(query)
        return self._passages[:top_k]


# --- Tool tests -----------------------------------------------------------------


def test_get_transaction_tool_returns_bounded_details(db_session):
    _seed_case(db_session)
    result = execute_tool(
        GetTransactionTool(), {"transaction_id": "txn_demo_1001"}, _ctx(db_session)
    )
    assert result["transaction_id"] == "txn_demo_1001"
    assert result["amount"] == 4500.0
    assert result["merchant_category"] == "electronics"


def test_get_transaction_tool_not_found_and_scope_and_rbac(db_session):
    _seed_case(db_session)
    with pytest.raises(ToolNotFoundError):
        execute_tool(
            GetTransactionTool(), {"transaction_id": "missing"}, _ctx(db_session)
        )
    with pytest.raises(ToolPermissionError, match="scope"):
        execute_tool(
            GetTransactionTool(),
            {"transaction_id": "txn_demo_1001"},
            _ctx(db_session, allowed_customer_id="someone_else"),
        )
    with pytest.raises(ToolPermissionError, match="api_client"):
        execute_tool(
            GetTransactionTool(),
            {"transaction_id": "txn_demo_1001"},
            _ctx(db_session, role=Role.API_CLIENT),
        )


def test_customer_history_is_bounded_window_and_excludes_target(db_session):
    _seed_case(db_session)
    result = execute_tool(
        GetCustomerHistoryTool(),
        {"customer_id": "customer_demo_101", "time_window_hours": 720, "limit": 2},
        _ctx(db_session, max_results=2),
    )
    assert result["total_count"] == 3
    assert result["returned_count"] == 2
    assert result["truncated"] is True
    assert result["excluded_transaction_id"] == "txn_demo_1001"
    returned_ids = [item["transaction_id"] for item in result["transactions"]]
    assert "txn_demo_1001" not in returned_ids
    assert returned_ids == ["txn_hist_003", "txn_hist_002"]

    short_window = execute_tool(
        GetCustomerHistoryTool(),
        {"customer_id": "customer_demo_101", "time_window_hours": 1},
        _ctx(db_session),
    )
    assert short_window["total_count"] == 0
    assert short_window["transactions"] == []


def test_customer_history_enforces_scope(db_session):
    _seed_case(db_session)
    with pytest.raises(ToolPermissionError, match="scope"):
        execute_tool(
            GetCustomerHistoryTool(),
            {"customer_id": "customer_other"},
            _ctx(db_session),
        )


def test_customer_aggregates_exclude_target_from_baseline(db_session):
    _seed_case(db_session)
    result = execute_tool(
        GetCustomerAggregatesTool(),
        {"customer_id": "customer_demo_101"},
        _ctx(db_session),
    )
    assert result["total_transactions"] == 4
    assert result["baseline_transactions"] == 3
    assert result["total_amount"] == 60.0
    assert result["average_amount"] == 20.0
    assert result["median_amount"] == 20.0
    assert result["max_amount"] == 30.0
    assert result["min_amount"] == 10.0
    assert result["distinct_merchants"] == 3
    assert result["distinct_countries"] == 1
    assert result["channel_counts"] == {"pos": 3}
    assert result["evidence_ref"] == "aggregate:customer_demo_101"


def test_compare_transaction_behavior_computes_deterministic_deviations(db_session):
    _seed_case(db_session)
    result = execute_tool(
        CompareTransactionBehaviorTool(),
        {"transaction_id": "txn_demo_1001"},
        _ctx(db_session),
    )
    assert result["baseline_transactions"] == 3
    assert result["target_amount"] == 4500.0
    assert result["baseline_average_amount"] == 20.0
    assert result["baseline_max_amount"] == 30.0
    assert result["amount_to_average_ratio"] == 225.0
    assert result["amount_z_score"] > 0
    assert result["exceeds_baseline_max"] is True
    assert result["new_merchant"] is True
    assert result["new_country"] is True
    assert result["new_device"] is True
    assert result["new_category"] is True
    assert result["new_payment_channel"] is True
    assert result["insufficient_baseline"] is False
    assert len(result["deviations"]) >= 6
    assert result["evidence_ref"] == "comparison:txn_demo_1001"


def test_compare_transaction_behavior_flags_insufficient_baseline(db_session):
    _submit(db_session, TARGET)
    result = execute_tool(
        CompareTransactionBehaviorTool(),
        {"transaction_id": "txn_demo_1001"},
        _ctx(db_session),
    )
    assert result["baseline_transactions"] == 0
    assert result["insufficient_baseline"] is True
    assert result["amount_to_average_ratio"] is None
    assert "No prior customer transactions" in result["deviations"][0]


def test_search_fraud_policies_stub_reports_unavailable(db_session):
    result = execute_tool(
        SearchFraudPoliciesTool(), {"query": "unusual amount"}, _ctx(db_session)
    )
    assert result["available"] is False
    assert result["passages"] == []
    assert "not available" in result["note"]


def test_search_fraud_policies_returns_references_from_retriever(db_session):
    retriever = StaticPolicyRetriever(
        [
            PolicyPassage(
                document_id="policy_demo_01",
                section="Unusual activity",
                page=2,
                chunk_text="Investigate large unusual transactions.",
                score=0.8,
            )
        ]
    )
    result = execute_tool(
        SearchFraudPoliciesTool(),
        {"query": "unusual amount", "top_k": 3},
        _ctx(db_session, retriever=retriever),
    )
    assert retriever.queries == ["unusual amount"]
    assert result["available"] is True
    assert result["note"] is None
    passage = result["passages"][0]
    assert passage["document_id"] == "policy_demo_01"
    assert passage["section"] == "Unusual activity"
    assert passage["page"] == 2
    assert passage["evidence_ref"] == policy_evidence_ref(
        "policy_demo_01", "Unusual activity"
    )


def test_create_investigation_report_persists_idempotently_and_audits(db_session):
    case_id, transaction_id = _seed_case(db_session)
    tool = CreateInvestigationReportTool()
    payload = {
        "case_id": case_id,
        "structured_report": _report_payload(case_id, transaction_id),
    }
    ctx = _ctx(
        db_session,
        case_id=case_id,
        agent_run_id="run_abc",
        prompt_version="v1",
    )
    first = execute_tool(tool, payload, ctx)
    second = execute_tool(tool, payload, ctx)

    assert first["created"] is True
    assert first["status"] == "pending_human_review"
    assert second["created"] is False
    assert db_session.query(InvestigationReport).count() == 1
    stored = db_session.query(InvestigationReport).one()
    assert stored.case_id == case_id
    assert stored.agent_run_id == "run_abc"
    assert stored.prompt_version == "v1"
    assert stored.report_json["status"] == "pending_human_review"
    case = case_service.get_case(db_session, case_id)
    assert case.status is CaseStatus.PENDING_HUMAN_REVIEW
    events = db_session.query(AuditEvent).filter_by(event_type="report_created").all()
    assert len(events) == 1
    assert events[0].actor_type == "agent"
    assert events[0].actor_id == "run_abc"


def test_create_investigation_report_validates_scope_role_and_schema(db_session):
    case_id, transaction_id = _seed_case(db_session)
    tool = CreateInvestigationReportTool()
    payload = {
        "case_id": case_id,
        "structured_report": _report_payload(case_id, transaction_id),
    }
    with pytest.raises(ToolPermissionError):
        execute_tool(
            tool,
            payload,
            _ctx(db_session, role=Role.AUDITOR, case_id=case_id, agent_run_id="r"),
        )
    with pytest.raises(ToolPermissionError, match="scope"):
        execute_tool(
            tool,
            payload,
            _ctx(
                db_session,
                case_id="case_other",
                agent_run_id="r",
                prompt_version="v1",
            ),
        )
    with pytest.raises(ToolExecutionError, match="agent_run_id"):
        execute_tool(tool, payload, _ctx(db_session, case_id=case_id))
    bad_report = _report_payload(case_id, transaction_id)
    bad_report["case_id"] = "case_wrong"
    with pytest.raises(ToolInputError):
        execute_tool(
            tool,
            {"case_id": case_id, "structured_report": bad_report},
            _ctx(db_session, case_id=case_id, agent_run_id="r", prompt_version="v1"),
        )
    ungrounded = _report_payload(case_id, transaction_id)
    ungrounded["findings"] = [
        {"type": "x", "statement": "claim", "evidence": []}
    ]
    with pytest.raises(ToolInputError, match="findings"):
        execute_tool(
            tool,
            {"case_id": case_id, "structured_report": ungrounded},
            _ctx(db_session, case_id=case_id, agent_run_id="r", prompt_version="v1"),
        )
    assert db_session.query(InvestigationReport).count() == 0


# --- Graph tests ----------------------------------------------------------------


def test_graph_produces_schema_valid_evidence_linked_report(db_session):
    case_id, transaction_id = _seed_case(db_session)
    llm = ScriptedLLM([_llm_response()])

    state = run_investigation_graph(db_session, case_id=case_id, llm=llm)

    report = InvestigationReportSchema.model_validate(state["report"])
    assert report.case_id == case_id
    assert report.transaction_id == transaction_id
    assert report.status is CaseStatus.PENDING_HUMAN_REVIEW
    assert report.model.name == "LightGBM"
    assert report.model.risk_score == 0.94
    assert report.model_outputs[0].threshold_version == "v1"
    assert report.observed_facts[0].evidence == [transaction_id]
    assert len(report.observed_facts) == 2
    allowed = set(state["evidence_ids"])
    for fact in report.observed_facts:
        assert set(fact.evidence).issubset(allowed)
    for finding in report.findings:
        assert set(finding.evidence).issubset(allowed)
    assert any("preliminary investigation" in item for item in report.limitations)
    assert any("Policy knowledge base" in item for item in report.missing_evidence)
    assert [call["tool"] for call in state["tool_calls"]] == [
        "get_transaction",
        "get_customer_history",
        "get_customer_aggregates",
        "compare_transaction_behavior",
        "search_fraud_policies",
    ]

    stored_case = case_service.get_case(db_session, case_id)
    assert stored_case.status is CaseStatus.PENDING_HUMAN_REVIEW
    stored_report = db_session.query(InvestigationReport).one()
    assert stored_report.agent_run_id == state["agent_run_id"]
    assert stored_report.prompt_version == "v1"
    assert stored_report.report_json["case_id"] == case_id
    saved_state = db_session.query(InvestigationAgentState).one()
    assert saved_state.state_status == "completed"
    assert saved_state.agent_run_id == state["agent_run_id"]


def test_graph_drops_ungrounded_findings_and_policy_references(db_session):
    case_id, transaction_id = _seed_case(db_session)
    response = _llm_response(
        findings=[
            {
                "type": "hallucinated",
                "statement": "A transaction that never existed.",
                "evidence": ["txn_fake_999"],
            },
            {
                "type": "grounded",
                "statement": "Grounded finding.",
                "evidence": [transaction_id],
            },
        ],
        policy_references=[
            {"document_id": "policy_demo_01", "section": "Unusual activity", "page": 2},
            {"document_id": "policy_missing", "section": "Nope"},
        ],
    )
    retriever = StaticPolicyRetriever(
        [
            PolicyPassage(
                document_id="policy_demo_01",
                section="Unusual activity",
                page=2,
                chunk_text="Investigate unusual transactions.",
            )
        ]
    )

    state = run_investigation_graph(
        db_session, case_id=case_id, llm=ScriptedLLM([response]), policy_retriever=retriever
    )
    report = InvestigationReportSchema.model_validate(state["report"])

    assert [finding.type for finding in report.findings] == ["grounded"]
    assert "txn_fake_999" not in str(report.model_dump())
    assert [ref.document_id for ref in report.policy_references] == ["policy_demo_01"]
    assert report.policy_references[0].page == 2
    assert any("ungrounded" in item for item in report.limitations)
    assert any("policy reference" in item for item in report.limitations)
    assert not any("Policy knowledge base" in item for item in report.missing_evidence)


class BrokenPolicyRetriever:
    available = True

    def search(self, query: str, *, top_k: int) -> list[PolicyPassage]:
        raise RuntimeError("vector store down")


def test_graph_records_tool_failures_as_missing_evidence(db_session):
    case_id, _ = _seed_case(db_session)
    response = _llm_response(observed_facts=[], findings=[], hypotheses=[])
    state = run_investigation_graph(
        db_session,
        case_id=case_id,
        llm=ScriptedLLM([response]),
        policy_retriever=BrokenPolicyRetriever(),
    )
    report = InvestigationReportSchema.model_validate(state["report"])
    policy_call = next(
        call for call in state["tool_calls"] if call["tool"] == "search_fraud_policies"
    )
    assert policy_call["status"] == "error"
    assert any("search_fraud_policies" in item for item in report.missing_evidence)
    assert len(report.observed_facts) >= 1
    # The deterministic comparison evidence is still available.
    comparison = next(
        call for call in state["tool_calls"] if call["tool"] == "compare_transaction_behavior"
    )
    assert comparison["status"] == "ok"


def test_graph_step_limit_and_time_budget(db_session):
    case_id, _ = _seed_case(db_session)
    with pytest.raises(AgentStepLimitError, match="2 steps"):
        run_investigation_graph(
            db_session, case_id=case_id, llm=ScriptedLLM([_llm_response()]), max_steps=2
        )


def test_graph_timeout_raises_agent_timeout(db_session):
    case_id, _ = _seed_case(db_session)
    with pytest.raises(AgentTimeoutError):
        run_investigation_graph(
            db_session,
            case_id=case_id,
            llm=SlowLLM(0.2, _llm_response()),
            timeout_seconds=0.1,
        )


def test_graph_resume_after_llm_failure_reuses_run_and_evidence(db_session):
    case_id, _ = _seed_case(db_session)
    llm = ScriptedLLM([LLMUnavailableError("down"), _llm_response()])

    with pytest.raises(LLMUnavailableError):
        run_investigation_graph(db_session, case_id=case_id, llm=llm)

    state_row = agent_state_service.get_state(db_session, case_id)
    assert state_row is not None
    assert state_row.state_status == "in_progress"
    first_run_id = state_row.agent_run_id
    saved = dict(state_row.state_json)
    assert saved.get("evidence")
    assert "analysis" not in saved

    resumed = run_investigation_graph(db_session, case_id=case_id, llm=llm)
    assert resumed["agent_run_id"] == first_run_id
    assert len(llm.calls) == 2
    assert "evidence" in resumed
    assert db_session.query(InvestigationReport).count() == 1


# --- Worker tests ---------------------------------------------------------------


def test_process_investigation_job_transitions_and_is_idempotent(db_session):
    case_id, transaction_id = _seed_case(db_session)
    llm = ScriptedLLM([_llm_response()])

    first = process_investigation_job(
        db_session, case_id=case_id, llm=llm, correlation_id="corr-1"
    )
    second = process_investigation_job(
        db_session, case_id=case_id, llm=llm, correlation_id="corr-1"
    )

    assert first.created_report is True
    assert first.skipped is False
    assert first.status is CaseStatus.PENDING_HUMAN_REVIEW
    assert first.transaction_id == transaction_id
    assert second.skipped is True
    assert second.created_report is False
    assert len(llm.calls) == 1
    assert db_session.query(InvestigationReport).count() == 1
    case = case_service.get_case(db_session, case_id)
    assert case.status is CaseStatus.PENDING_HUMAN_REVIEW
    event_types = [event.event_type for event in db_session.query(AuditEvent).all()]
    assert "investigation_started" in event_types
    assert "report_created" in event_types


def test_process_investigation_job_skips_finally_reviewed_case(db_session):
    case_id, _ = _seed_case(db_session)
    case = case_service.get_case(db_session, case_id)
    case_service.set_case_status(db_session, case, CaseStatus.NOT_FRAUD)
    llm = ScriptedLLM([])

    result = process_investigation_job(db_session, case_id=case_id, llm=llm)

    assert result.skipped is True
    assert result.status is CaseStatus.NOT_FRAUD
    assert llm.calls == []
    assert db_session.query(InvestigationReport).count() == 0


def test_process_investigation_job_failure_marks_error_and_audits(db_session):
    case_id, _ = _seed_case(db_session)
    llm = ScriptedLLM([LLMUnavailableError("groq down"), _llm_response()])

    with pytest.raises(LLMUnavailableError):
        process_investigation_job(db_session, case_id=case_id, llm=llm)

    case = case_service.get_case(db_session, case_id)
    assert case.status is CaseStatus.ERROR
    failures = db_session.query(AuditEvent).filter_by(event_type="investigation_failed").all()
    assert len(failures) == 1
    assert failures[0].event_metadata["error_type"] == "LLMUnavailableError"
    assert failures[0].actor_type == "agent"

    first_state = agent_state_service.get_state(db_session, case_id)
    first_run_id = first_state.agent_run_id

    second = process_investigation_job(db_session, case_id=case_id, llm=llm)
    assert second.created_report is True
    assert second.status is CaseStatus.PENDING_HUMAN_REVIEW
    assert second.agent_run_id == first_run_id
    assert db_session.query(InvestigationReport).count() == 1


@dataclass
class RecordingDeliveryChannel:
    acked: list[int] = field(default_factory=list)
    nacked: list[tuple[int, bool]] = field(default_factory=list)
    published: list[dict] = field(default_factory=list)
    fail_publish: bool = False

    def basic_ack(self, delivery_tag: int) -> None:
        self.acked.append(delivery_tag)

    def basic_nack(self, delivery_tag: int, requeue: bool = True) -> None:
        self.nacked.append((delivery_tag, requeue))

    def basic_publish(self, **kwargs) -> None:
        if self.fail_publish:
            raise OSError("channel closed")
        self.published.append(kwargs)


def _run_delivery(
    db_session_factory,
    *,
    llm,
    body: bytes,
    headers: dict | None = None,
    channel: RecordingDeliveryChannel | None = None,
):
    channel = channel or RecordingDeliveryChannel()
    method = SimpleNamespace(delivery_tag=7)
    properties = SimpleNamespace(
        headers=headers if headers is not None else {ATTEMPT_HEADER: 1},
        correlation_id="corr-delivery",
        message_id="msg-1",
    )
    handle_investigation_delivery(
        channel,
        method,
        properties,
        body,
        session_factory=db_session_factory,
        llm=llm,
    )
    return channel


def test_delivery_acks_after_report_persisted(
    db_session, db_session_factory
):
    case_id, _ = _seed_case(db_session)
    body, _ = build_investigation_job(case_id).to_amqp()

    channel = _run_delivery(
        db_session_factory, llm=ScriptedLLM([_llm_response()]), body=body
    )

    assert channel.acked == [7]
    assert channel.nacked == []
    assert channel.published == []
    db_session.expire_all()
    assert db_session.query(InvestigationReport).count() == 1
    assert case_service.get_case(db_session, case_id).status is CaseStatus.PENDING_HUMAN_REVIEW


def test_delivery_dead_letters_malformed_missing_and_wrong_job_type(
    db_session, db_session_factory
):
    channel = _run_delivery(
        db_session_factory, llm=ScriptedLLM([]), body=b"not-json"
    )
    assert channel.acked == []
    assert channel.nacked == [(7, False)]

    missing_body, _ = build_investigation_job("case_missing").to_amqp()
    channel = _run_delivery(
        db_session_factory, llm=ScriptedLLM([]), body=missing_body
    )
    assert channel.acked == []
    assert channel.nacked == [(7, False)]
    assert channel.published == []

    wrong_body, _ = build_scoring_job("txn_demo_1001").to_amqp()
    channel = _run_delivery(
        db_session_factory, llm=ScriptedLLM([]), body=wrong_body
    )
    assert channel.acked == []
    assert channel.nacked == [(7, False)]


def test_delivery_retries_transient_failure_and_marks_case_error(
    db_session, db_session_factory
):
    case_id, _ = _seed_case(db_session)
    body, _ = build_investigation_job(case_id).to_amqp()
    channel = _run_delivery(
        db_session_factory,
        llm=ScriptedLLM([LLMUnavailableError("down")]),
        body=body,
    )

    assert channel.acked == [7]
    assert channel.nacked == []
    assert len(channel.published) == 1
    sent = channel.published[0]
    assert sent["exchange"] == RETRY_EXCHANGE
    assert sent["routing_key"] == "investigation.retry.1"
    assert sent["body"] == body
    assert sent["properties"].delivery_mode == 2
    assert sent["properties"].headers[ATTEMPT_HEADER] == 2
    assert sent["properties"].correlation_id == "corr-delivery"
    db_session.expire_all()
    assert case_service.get_case(db_session, case_id).status is CaseStatus.ERROR
    assert (
        db_session.query(AuditEvent).filter_by(event_type="investigation_failed").count()
        == 1
    )


def test_delivery_last_attempt_dead_letters(
    db_session, db_session_factory
):
    case_id, _ = _seed_case(db_session)
    body, _ = build_investigation_job(case_id).to_amqp()
    channel = _run_delivery(
        db_session_factory,
        llm=ScriptedLLM([LLMUnavailableError("down")]),
        body=body,
        headers={ATTEMPT_HEADER: 3},
    )
    assert channel.acked == []
    assert channel.nacked == [(7, False)]
    assert channel.published == []


def test_delivery_retry_publish_failure_dead_letters(
    db_session, db_session_factory
):
    case_id, _ = _seed_case(db_session)
    body, _ = build_investigation_job(case_id).to_amqp()
    channel = RecordingDeliveryChannel(fail_publish=True)
    _run_delivery(
        db_session_factory,
        llm=ScriptedLLM([LLMUnavailableError("down")]),
        body=body,
        channel=channel,
    )
    assert channel.acked == []
    assert channel.nacked == [(7, False)]
