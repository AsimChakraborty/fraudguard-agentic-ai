import pytest
from pydantic import ValidationError

from app.schemas.report import InvestigationReportSchema


def _base_report() -> dict:
    return {
        "case_id": "case_demo_1001",
        "transaction_id": "txn_demo_1001",
        "model": {"name": "LightGBM", "version": "1.0", "risk_score": 0.94},
        "recommendation": "Human review required",
        "status": "pending_human_review",
    }


def test_report_separates_facts_model_outputs_hypotheses_and_missing_evidence():
    report = InvestigationReportSchema.model_validate(
        {
            **_base_report(),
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
                    "statement": "Transaction amount is 4500 USD.",
                    "evidence": ["txn_demo_1001"],
                }
            ],
            "findings": [
                {
                    "type": "behavioral_deviation",
                    "statement": "Amount exceeds history.",
                    "evidence": ["comparison:txn_demo_1001"],
                }
            ],
            "hypotheses": [
                {
                    "statement": "Possible account takeover.",
                    "rationale": "New device and large amount.",
                    "evidence": ["comparison:txn_demo_1001"],
                }
            ],
            "policy_references": [
                {"document_id": "policy_demo_01", "section": "Unusual activity", "page": 2}
            ],
            "limitations": ["Synthetic data only."],
            "missing_evidence": ["No customer contact record."],
        }
    )
    assert report.model_outputs[0].threshold_version == "v1"
    assert report.observed_facts[0].evidence == ["txn_demo_1001"]
    assert report.hypotheses[0].statement == "Possible account takeover."
    assert report.missing_evidence == ["No customer contact record."]


def test_observed_facts_require_evidence():
    with pytest.raises(ValidationError):
        InvestigationReportSchema.model_validate(
            {
                **_base_report(),
                "observed_facts": [{"statement": "Unsupported claim", "evidence": []}],
            }
        )


def test_policy_reference_page_must_be_positive():
    with pytest.raises(ValidationError):
        InvestigationReportSchema.model_validate(
            {
                **_base_report(),
                "policy_references": [{"document_id": "policy_demo_01", "page": 0}],
            }
        )
