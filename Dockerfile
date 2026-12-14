# The image the scheduled Cloud Run jobs run (ADR 0025). Built by GitHub Actions, never on the
# laptop. Base images are pinned to digests; Dependabot proposes updates (ADR 0024).

# uv, as its own stage so Dependabot sees and updates it like any base image.
FROM ghcr.io/astral-sh/uv:0.13.15@sha256:9e1afff0fa28872489c48436636abdb8b81f1a7cb4ad2052e73cb28b834f0027 AS uv

# --- Build: resolve the locked dependencies, then install the project into one venv ---------
FROM python:3.12-slim@sha256:5b5fe805d367f8f5a359ded6ab2652b7f9a206453ee6ee789c0045ba6ec15016 AS build
COPY --from=uv /uv /bin/uv

ENV UV_COMPILE_BYTECODE=1 \
    UV_LINK_MODE=copy \
    UV_PYTHON_DOWNLOADS=never \
    UV_PROJECT_ENVIRONMENT=/app/.venv
WORKDIR /src

# Dependencies first, so a code-only change reuses this layer.
COPY pyproject.toml uv.lock ./
RUN uv sync --frozen --no-dev --no-install-project

COPY README.md ./
COPY src ./src
RUN uv sync --frozen --no-dev --no-editable

# --- Run: the venv on a clean base, no uv, no source tree, not root ------------------------
FROM python:3.12-slim@sha256:5b5fe805d367f8f5a359ded6ab2652b7f9a206453ee6ee789c0045ba6ec15016

RUN useradd --system --uid 10001 --no-create-home fh
COPY --from=build /app/.venv /app/.venv

ENV PATH=/app/.venv/bin:$PATH \
    PYTHONUNBUFFERED=1 \
    FH_DATA_DIR=/tmp/fantasy-helper
WORKDIR /app
USER fh

ENTRYPOINT ["fh"]
CMD ["--help"]
