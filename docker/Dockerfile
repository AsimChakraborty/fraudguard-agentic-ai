# syntax=docker/dockerfile:1.7
# Multi-stage image shared by the API and both workers (different entrypoints).

FROM ghcr.io/astral-sh/uv:python3.12-bookworm-slim AS builder

ENV UV_COMPILE_BYTECODE=1 \
    UV_LINK_MODE=copy \
    UV_PYTHON_DOWNLOADS=never

WORKDIR /app

COPY pyproject.toml uv.lock ./
RUN --mount=type=cache,target=/root/.cache/uv \
    uv sync --frozen --no-install-project --no-dev --extra ml --extra rag

COPY app ./app
COPY workers ./workers
COPY agents ./agents
COPY rag ./rag
COPY scripts ./scripts
COPY alembic ./alembic
COPY alembic.ini ./
COPY model ./model
COPY policies ./policies
COPY ui ./ui

RUN --mount=type=cache,target=/root/.cache/uv \
    uv sync --frozen --no-dev --extra ml --extra rag

FROM ghcr.io/astral-sh/uv:python3.12-bookworm-slim AS runtime

RUN groupadd --system app && useradd --system --gid app --create-home app

WORKDIR /app

COPY --from=builder --chown=app:app /app /app

ENV PATH="/app/.venv/bin:${PATH}" \
    PYTHONUNBUFFERED=1 \
    PYTHONDONTWRITEBYTECODE=1

USER app

EXPOSE 8000

CMD ["uvicorn", "app.main:app", "--host", "0.0.0.0", "--port", "8000"]
