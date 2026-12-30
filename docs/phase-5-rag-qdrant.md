# Phase 5 — RAG Policy Knowledge Base on Qdrant

Status: complete (gate passed with in-memory Qdrant + deterministic test embeddings; live embeddings require `uv sync --extra rag` and a running Qdrant)
Date: December 29, 2026
Related plan: `doc/implementation-plan.md` § Phase 5
Related spec: `doc/spec.md` §6, §9, FR-06
Guidelines: `doc/DEVELOPMENT_GUIDELINES.md`

## Goal

Ground investigation reports in approved synthetic policy documents with
traceable citations, storing policy vectors in Qdrant (not Postgres/pgvector).

## What was built

| File | Responsibility |
|---|---|
| `policies/sample_policies/*.md` | Three synthetic policies (unusual activity, account takeover typology, investigator checklist) with section headings for citation. |
| `rag/chunking.py` | `PolicyChunk`/`PolicyDocument`; markdown/text chunking with overlap, heading-derived `section`, form-feed `page`, and stable filename-derived `document_id`. |
| `rag/embeddings.py` | `Embedder` protocol and lazy `SentenceTransformerEmbedder` (pinned `EMBEDDING_MODEL`, normalized vectors; requires the `rag` extra). |
| `rag/ingestion.py` | Qdrant collection setup (cosine, dimension check), deterministic UUIDv5 point IDs, per-document stale-chunk replacement, batched embeddings/upserts, idempotent re-ingest. |
| `rag/retrieval.py` | `QdrantPolicyRetriever` implementing `PolicyRetriever`: availability check, query embedding, bounded top-k cosine search returning `PolicyPassage` with `document_id`, `section`, `page`, `chunk_text`, `score`; `from_settings` factory. |
| `scripts/ingest_policies.py` | CLI to ingest a policy directory into `QDRANT_COLLECTION`; supports `--recreate-collection`, `--max-chars`, `--overlap-chars`. |
| `app/core/config.py`, `.env.example` | Added `QDRANT_URL`, `QDRANT_API_KEY`, `QDRANT_COLLECTION`, `QDRANT_TIMEOUT_SECONDS`. |
| `workers/investigation_worker.py` | `main()` constructs `QdrantPolicyRetriever.from_settings(settings)` and passes it to `InvestigationWorker`; falls back to no retriever if construction fails. |
| `app/services/readiness.py`, `app/api/routes/health.py` | `/ready` now also probes Qdrant (`checks.qdrant`). |
| `pyproject.toml` | Replaced `pgvector` with `qdrant-client>=1.12`. |
| `alembic/versions/0001_initial_schema.py` | Removed the `CREATE EXTENSION vector` step; no Postgres vector storage. |
| `tests/unit/test_rag.py`, `tests/integration/test_rag_policy_retrieval.py` | Chunk metadata/overlap/pages, sample loading, idempotent ingest, stale chunk replacement, dimension mismatch, unavailable Qdrant handling, tool wiring, graph citations resolving to stored Qdrant payloads. |

## Data flow

1. `scripts/ingest_policies.py` loads `policies/sample_policies/*.md`, chunks by
   section/page, embeds with Sentence Transformers, and upserts points into the
   `fraudguard_policies` Qdrant collection.
2. The investigation worker builds `QdrantPolicyRetriever` and passes it into
   the LangGraph `ToolContext`.
3. `search_fraud_policies` embeds the query, runs top-k cosine search, and
   returns passages with `evidence_ref` (`policy:<document_id>#<section>`).
4. `agents/graph.py` grounds LLM `policy_references` against retrieved passages;
   unresolved citations are dropped with a limitation note. `missing_evidence`
   records that policy retrieval is unavailable when Qdrant/collection is absent.

## Commands

```bash
uv sync --extra rag
uv run python -m scripts.ingest_policies
uv run python -m workers.investigation_worker
```

Environment: `QDRANT_URL` (default `http://localhost:6333`), optional
`QDRANT_API_KEY`, `QDRANT_COLLECTION` (default `fraudguard_policies`),
`EMBEDDING_MODEL` (default `sentence-transformers/all-MiniLM-L6-v2`).

## Verification

```bash
uv run ruff check .          # All checks passed!
uv run pytest -q             # 201 passed
```

The gate is verified with a fake deterministic embedder and in-memory Qdrant:
a report cites a retrieved policy passage, and the citation resolves to the
stored Qdrant payload for that `document_id` and `section`. Live embedding
download/inference and a live Qdrant server were not exercised in this
environment.

## Known limitations

- Chunking is character-window based with heading/page metadata; PDFs are not
  parsed yet (convert to text/markdown first).
- Only `document_id` has a payload index; section/page are not filtered server
  side.
- Query embedding happens per tool call; the Sentence Transformers model loads
  lazily on first use in the worker process.
- If Qdrant is down at worker start, retrieval reports unavailable and the graph
  records missing policy evidence; the retriever is not re-probed per message
  beyond its availability check.
- Embedding model changes require recreating the collection (`--recreate-collection`
  or a new `QDRANT_COLLECTION`) because vector dimensions are validated on ingest.

## Next step

Phase 6 — human review, audit logging, and security hardening.
