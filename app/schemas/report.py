"""Pydantic schema for structured investigation reports (spec §11.3, FR-04)."""

from __future__ import annotations

from datetime import datetime

from pydantic import BaseModel, ConfigDict, Field

from app.core.enums import CaseStatus


class ModelSummary(BaseModel):
    """Model identity and score recorded with a report."""

    model_config = ConfigDict(extra="forbid")

    name: str = Field(min_length=1, max_length=64)
    version: str = Field(min_length=1, max_length=32)
    risk_score: float = Field(ge=0.0, le=1.0)


class ModelOutput(BaseModel):
    """Authoritative model output copied from the stored prediction."""

    model_config = ConfigDict(extra="forbid")

    name: str = Field(min_length=1, max_length=64)
    version: str = Field(min_length=1, max_length=32)
    risk_score: float = Field(ge=0.0, le=1.0)
    threshold_version: str = Field(min_length=1, max_length=32)
    scored_at: datetime


class ObservedFact(BaseModel):
    """A fact observed in retrieved evidence, with citations."""

    model_config = ConfigDict(extra="forbid")

    statement: str = Field(min_length=1, max_length=2000)
    evidence: list[str] = Field(min_length=1)


class Finding(BaseModel):
    """An observation with evidence references supporting it."""

    model_config = ConfigDict(extra="forbid")

    type: str = Field(min_length=1, max_length=64)
    statement: str = Field(min_length=1, max_length=2000)
    evidence: list[str] = Field(min_length=1)


class Hypothesis(BaseModel):
    """A possible explanation explicitly separated from observed facts."""

    model_config = ConfigDict(extra="forbid")

    statement: str = Field(min_length=1, max_length=2000)
    rationale: str = Field(default="", max_length=2000)
    evidence: list[str] = Field(default_factory=list)


class PolicyReference(BaseModel):
    """A citation to an ingested policy document passage."""

    model_config = ConfigDict(extra="forbid")

    document_id: str = Field(min_length=1, max_length=128)
    section: str | None = Field(default=None, max_length=256)
    page: int | None = Field(default=None, ge=1)


class InvestigationReportSchema(BaseModel):
    """Structured, evidence-linked agent report awaiting human review."""

    model_config = ConfigDict(extra="forbid")

    case_id: str = Field(min_length=1, max_length=64)
    transaction_id: str = Field(min_length=1, max_length=64)
    model: ModelSummary
    model_outputs: list[ModelOutput] = Field(default_factory=list)
    observed_facts: list[ObservedFact] = Field(default_factory=list)
    findings: list[Finding] = Field(default_factory=list)
    hypotheses: list[Hypothesis] = Field(default_factory=list)
    policy_references: list[PolicyReference] = Field(default_factory=list)
    limitations: list[str] = Field(default_factory=list)
    missing_evidence: list[str] = Field(default_factory=list)
    recommendation: str = Field(min_length=1, max_length=500)
    status: CaseStatus
