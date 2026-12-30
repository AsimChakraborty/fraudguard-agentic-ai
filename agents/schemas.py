"""Schemas for the structured JSON returned by the investigation LLM."""

from __future__ import annotations

from pydantic import BaseModel, ConfigDict, Field

from app.schemas.report import PolicyReference


class LLMFact(BaseModel):
    """An observed fact returned by the LLM with candidate evidence refs."""

    model_config = ConfigDict(extra="ignore")

    statement: str = Field(min_length=1, max_length=2000)
    evidence: list[str] = Field(default_factory=list)


class LLMFinding(LLMFact):
    """A finding returned by the LLM with candidate evidence refs."""

    type: str = Field(min_length=1, max_length=64)


class LLMHypothesis(BaseModel):
    """A hypothesis explicitly kept separate from observed facts."""

    model_config = ConfigDict(extra="ignore")

    statement: str = Field(min_length=1, max_length=2000)
    rationale: str = Field(default="", max_length=2000)
    evidence: list[str] = Field(default_factory=list)


class LLMAnalysis(BaseModel):
    """Validated LLM analysis before deterministic grounding into a report."""

    model_config = ConfigDict(extra="ignore")

    observed_facts: list[LLMFact] = Field(default_factory=list, max_length=50)
    findings: list[LLMFinding] = Field(default_factory=list, max_length=50)
    hypotheses: list[LLMHypothesis] = Field(default_factory=list, max_length=50)
    limitations: list[str] = Field(default_factory=list, max_length=50)
    missing_evidence: list[str] = Field(default_factory=list, max_length=50)
    recommendation: str = Field(default="Human review required", max_length=500)
    policy_references: list[PolicyReference] = Field(default_factory=list, max_length=20)
