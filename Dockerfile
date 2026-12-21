FROM node:26.15.1-alpine AS frontend-build

WORKDIR /src/frontend
COPY frontend/package.json frontend/package-lock.json ./
RUN npm ci
COPY frontend/ ./
RUN npm run build

FROM ghcr.io/astral-sh/uv:0.14.0 AS uv-bin

FROM python:3.12.16-slim AS runtime
ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    UV_PROJECT_ENVIRONMENT=/app/backend/.venv \
    UV_NO_DEV=1 \
    EOD_STATIC_DIR=/app/frontend/dist

WORKDIR /app/backend
COPY --from=uv-bin /uv /uvx /bin/
COPY backend/pyproject.toml backend/uv.lock ./
RUN uv sync --frozen --no-dev --extra postgres --no-install-project
COPY backend/app ./app
COPY --from=frontend-build /src/frontend/dist /app/frontend/dist

EXPOSE 10000
USER 65532:1000
CMD ["sh", "-c", "exec /app/backend/.venv/bin/uvicorn app.main:app --host 0.0.0.0 --port \"${PORT:-10000}\" --no-proxy-headers"]
