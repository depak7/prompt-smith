# PromptSmith gateway image.

# The dashboard (ui/) builds into src/promptsmith/ui/dist.
FROM node:22-alpine AS ui
WORKDIR /app/ui
COPY ui/package.json ui/package-lock.json ./
RUN npm ci --no-audit --no-fund
COPY ui/ ./
RUN npm run build

FROM python:3.12-slim AS build
COPY --from=ghcr.io/astral-sh/uv:0.11.3 /uv /usr/local/bin/uv
WORKDIR /app
ENV UV_COMPILE_BYTECODE=1 UV_LINK_MODE=copy
COPY pyproject.toml uv.lock README.md ./
RUN uv sync --frozen --no-dev --extra flagsmith --no-install-project
COPY src ./src
COPY --from=ui /app/src/promptsmith/ui/dist ./src/promptsmith/ui/dist
RUN uv sync --frozen --no-dev --extra flagsmith --no-editable

FROM python:3.12-slim
RUN useradd --system --uid 10001 promptsmith
COPY --from=build /app/.venv /app/.venv
ENV PATH=/app/.venv/bin:$PATH PYTHONUNBUFFERED=1
USER promptsmith
EXPOSE 8080
HEALTHCHECK --interval=5s --timeout=3s --retries=12 \
  CMD python -c "import urllib.request; urllib.request.urlopen('http://localhost:8080/healthz')"
CMD ["promptsmith"]
