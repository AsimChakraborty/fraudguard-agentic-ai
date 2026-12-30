"""Policy retrieval interface and search tool (Qdrant-backed retrieval in Phase 5)."""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass
from typing import Any, Protocol

from pydantic import BaseModel, ConfigDict, Field

from agents.tools.base import Tool, ToolExecutionError
from agents.tools.context import ToolContext


@dataclass(frozen=True, slots=True)
class PolicyPassage:
    """A retrieved policy chunk with traceable source metadata."""

    document_id: str
    section: str | None = None
    page: int | None = None
    chunk_text: str = ""
    score: float | None = None


class PolicyRetriever(Protocol):
    """Interface implemented by the Qdrant policy retriever in Phase 5."""

    available: bool

    def search(self, query: str, *, top_k: int) -> list[PolicyPassage]: ...


class NullPolicyRetriever:
    """Fallback retriever used when no policy knowledge base is configured."""

    available = False

    def search(self, query: str, *, top_k: int) -> list[PolicyPassage]:
        return []


def policy_evidence_ref(document_id: str, section: str | None) -> str:
    """Return the evidence reference used in prompts and report validation."""
    if section:
        return f"policy:{document_id}#{section}"
    return f"policy:{document_id}"


def _passage_to_dict(passage: PolicyPassage | Mapping[str, Any]) -> dict[str, Any] | None:
    if isinstance(passage, Mapping):
        document_id = passage.get("document_id")
        section = passage.get("section")
        page = passage.get("page")
        chunk_text = passage.get("chunk_text", "")
        score = passage.get("score")
    else:
        document_id = passage.document_id
        section = passage.section
        page = passage.page
        chunk_text = passage.chunk_text
        score = passage.score
    if not isinstance(document_id, str) or not document_id:
        return None
    normalized_section = str(section) if section is not None else None
    normalized_page = int(page) if isinstance(page, int) and page >= 1 else None
    normalized_score = float(score) if isinstance(score, (int, float)) else None
    return {
        "document_id": document_id[:128],
        "section": normalized_section[:256] if normalized_section else None,
        "page": normalized_page,
        "chunk_text": str(chunk_text)[:2000],
        "score": normalized_score,
        "evidence_ref": policy_evidence_ref(document_id[:128], normalized_section),
    }


class SearchFraudPoliciesInput(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)

    query: str = Field(min_length=1, max_length=500)
    top_k: int = Field(default=5, ge=1, le=10)


class SearchFraudPoliciesTool(Tool[SearchFraudPoliciesInput]):
    """Search approved fraud-policy passages and return source references."""

    name = "search_fraud_policies"
    input_model = SearchFraudPoliciesInput

    def run(self, payload: SearchFraudPoliciesInput, ctx: ToolContext) -> dict[str, Any]:
        retriever = ctx.policy_retriever or NullPolicyRetriever()
        try:
            passages = retriever.search(payload.query, top_k=payload.top_k)
        except Exception as exc:
            raise ToolExecutionError(
                f"policy retrieval failed: {type(exc).__name__}"
            ) from exc
        available = bool(getattr(retriever, "available", True))
        normalized = [
            item
            for item in (_passage_to_dict(passage) for passage in passages[: payload.top_k])
            if item is not None
        ]
        if available:
            note = None if normalized else "No relevant policy passages were retrieved."
        else:
            note = "Policy knowledge base retrieval is not available yet."
        return {
            "query": payload.query,
            "available": available,
            "passages": normalized,
            "note": note,
        }
