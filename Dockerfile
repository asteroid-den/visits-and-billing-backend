# syntax=docker/dockerfile:1

# Base images pinned to a release and its digest: a rebuild gets the same Python, not whatever the floating tag points
# at that day

# --- dependencies in a venv (uv stays in this stage) ------------------------------------------
FROM python:3.14.11-slim-trixie@sha256:4f5e968fa5626f4e8cd05b669f930d985d25643c98017d71e4a013f42c5debe0 AS build
COPY --from=ghcr.io/astral-sh/uv:0.13.6@sha256:af22a52f5eafef3d78e551599d405c02df61919d18028f0cea8eda93bc9986d0 /uv /bin/uv
ENV UV_COMPILE_BYTECODE=1 UV_LINK_MODE=copy UV_PYTHON_DOWNLOADS=never
WORKDIR /app
COPY pyproject.toml uv.lock .python-version ./
RUN --mount=type=cache,target=/root/.cache/uv uv sync --locked --no-dev

# --- runtime ----------------------------------------------------------------------------------
FROM python:3.14.11-slim-trixie@sha256:4f5e968fa5626f4e8cd05b669f930d985d25643c98017d71e4a013f42c5debe0
WORKDIR /app
COPY --from=build /app/.venv /app/.venv
# The migrations travel with the app: compose's `migrate` runs `alembic upgrade head` from this same image
COPY alembic.ini ./
COPY app ./app

RUN useradd --create-home --uid 1000 app
USER app

# No .env in the image: settings come from the environment at runtime
ENV PATH=/app/.venv/bin:$PATH \
    PYTHONUNBUFFERED=1
EXPOSE 8000
HEALTHCHECK --interval=30s --timeout=5s --start-period=10s --retries=3 \
    CMD ["python", "-m", "app.health"]
CMD ["python", "-m", "app.main"]
