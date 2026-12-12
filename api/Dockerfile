# Cradle API image for Railway. Small, non root, no server version header.
FROM python:3.13-slim AS base
ENV PYTHONDONTWRITEBYTECODE=1 PYTHONUNBUFFERED=1 UV_COMPILE_BYTECODE=1 UV_LINK_MODE=copy
COPY --from=ghcr.io/astral-sh/uv:0.13 /uv /usr/local/bin/uv
WORKDIR /app

COPY pyproject.toml uv.lock ./
RUN uv sync --frozen --no-dev --no-install-project

COPY alembic.ini ./
COPY alembic ./alembic
COPY cradle ./cradle

RUN useradd --create-home --uid 10001 cradle
USER cradle
ENV PATH="/app/.venv/bin:$PATH" PORT=8000
EXPOSE 8000
# Migrations run before the server starts; Railway restarts the container if /healthz fails.
CMD ["sh", "-c", "alembic upgrade head && exec uvicorn cradle.main:app --host 0.0.0.0 --port ${PORT} --no-server-header --no-access-log"]
