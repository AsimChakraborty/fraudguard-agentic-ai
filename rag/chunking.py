"""Chunk policy documents into traceable, overlapping passages (FR-06)."""

from __future__ import annotations

import re
from dataclasses import dataclass
from pathlib import Path

DEFAULT_MAX_CHARS = 800
DEFAULT_OVERLAP_CHARS = 120
SUPPORTED_SUFFIXES = {".md", ".txt"}

_HEADING_RE = re.compile(r"^(#{1,6})\s+(.+?)\s*#*\s*$")
_NAME_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_-]*$")


@dataclass(frozen=True, slots=True)
class PolicyChunk:
    """One chunk of a policy document with source metadata for citations."""

    document_id: str
    section: str | None
    page: int | None
    chunk_index: int
    chunk_text: str


@dataclass(frozen=True, slots=True)
class PolicyDocument:
    """A raw policy file loaded from disk."""

    document_id: str
    path: Path
    text: str


def _normalize_section_text(text: str) -> str:
    paragraphs = [
        " ".join(paragraph.split())
        for paragraph in re.split(r"\n\s*\n", text)
        if paragraph.strip()
    ]
    return "\n\n".join(paragraphs)


def _chunk_section(text: str, *, max_chars: int, overlap_chars: int) -> list[str]:
    normalized = _normalize_section_text(text)
    if not normalized:
        return []
    if len(normalized) <= max_chars:
        return [normalized]

    chunks: list[str] = []
    start = 0
    length = len(normalized)
    while start < length:
        end = min(start + max_chars, length)
        if end < length:
            window = normalized[start:end]
            cut = 0
            for separator in ("\n\n", ". ", " "):
                index = window.rfind(separator)
                if index >= max_chars // 2:
                    cut = index + len(separator)
                    break
            if cut:
                end = start + cut
        piece = normalized[start:end].strip()
        if piece:
            chunks.append(piece)
        if end >= length:
            break
        next_start = max(end - overlap_chars, start + 1)
        if overlap_chars and next_start > 0 and not normalized[next_start - 1].isspace():
            space = normalized.find(" ", next_start, end)
            if space != -1:
                next_start = space + 1
        start = next_start
    return chunks


def sort_document_id(path: Path) -> str:
    """Return a stable document id derived from a policy filename."""
    document_id = path.stem.strip()
    if not _NAME_RE.match(document_id):
        raise ValueError(
            f"policy filename must use letters, digits, '-' or '_': {path.name}"
        )
    return document_id


def chunk_document(
    document_id: str,
    text: str,
    *,
    max_chars: int = DEFAULT_MAX_CHARS,
    overlap_chars: int = DEFAULT_OVERLAP_CHARS,
) -> list[PolicyChunk]:
    """Split markdown/text into chunks that retain document, section, and page."""
    if not document_id.strip():
        raise ValueError("document_id is required")
    if max_chars < 50:
        raise ValueError("max_chars must be at least 50")
    if overlap_chars < 0 or overlap_chars >= max_chars:
        raise ValueError("overlap_chars must be >= 0 and smaller than max_chars")

    chunks: list[PolicyChunk] = []
    chunk_index = 0
    pages = text.split("\f")
    for page_number, page_text in enumerate(pages, start=1):
        section: str | None = None
        buffers: list[tuple[str | None, list[str]]] = []
        current_lines: list[str] = []

        for line in page_text.splitlines():
            match = _HEADING_RE.match(line.strip())
            if match:
                if current_lines:
                    buffers.append((section, current_lines))
                    current_lines = []
                level = len(match.group(1))
                heading = match.group(2).strip()
                section = heading if level >= 2 else None
                continue
            current_lines.append(line)
        if current_lines:
            buffers.append((section, current_lines))

        for section_name, lines in buffers:
            section_text = "\n".join(lines)
            for piece in _chunk_section(
                section_text, max_chars=max_chars, overlap_chars=overlap_chars
            ):
                chunks.append(
                    PolicyChunk(
                        document_id=document_id,
                        section=section_name,
                        page=page_number,
                        chunk_index=chunk_index,
                        chunk_text=piece,
                    )
                )
                chunk_index += 1
    return chunks


def load_policy_documents(directory: Path) -> list[PolicyDocument]:
    """Load supported policy files from a directory in deterministic order."""
    if not directory.exists():
        raise FileNotFoundError(f"policy directory not found: {directory}")
    if not directory.is_dir():
        raise NotADirectoryError(f"policy path is not a directory: {directory}")
    documents: list[PolicyDocument] = []
    for path in sorted(directory.iterdir()):
        if not path.is_file() or path.suffix.lower() not in SUPPORTED_SUFFIXES:
            continue
        documents.append(
            PolicyDocument(
                document_id=sort_document_id(path),
                path=path,
                text=path.read_text(encoding="utf-8"),
            )
        )
    return documents
