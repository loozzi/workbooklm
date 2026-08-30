# Runs the ARQ ingestion worker (workers/settings.py:WorkerSettings). Build context
# is src/ (where pyproject.toml and uv.lock live), set from docker-compose-dev.yaml.
FROM python:3.13-slim

RUN pip install --no-cache-dir uv

WORKDIR /app

# Dependencies first so code-only changes don't invalidate the uv sync layer.
COPY pyproject.toml uv.lock ./
RUN uv sync --frozen --no-dev --no-install-project

COPY . .
RUN uv sync --frozen --no-dev

CMD ["uv", "run", "arq", "workers.settings.WorkerSettings"]
