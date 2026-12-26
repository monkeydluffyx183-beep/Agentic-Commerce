# Backend image: FastAPI app + MCP server (mounted together in api/app/main.py).
# Ollama is NOT containerized here (prompt.md s65) -- the app connects out to
# OLLAMA_BASE_URL, which docker-compose.yml points at host.docker.internal so
# the container can reach an Ollama instance running on the host.
FROM python:3.12-slim

WORKDIR /app

# psycopg[binary] ships its own libpq; build-essential covers anything else
# with a native extension that lacks a manylinux wheel for this base image.
RUN apt-get update && apt-get install -y --no-install-recommends \
    build-essential \
    && rm -rf /var/lib/apt/lists/*

COPY sdk/pyproject.toml sdk/pyproject.toml
COPY sdk/agent_commerce sdk/agent_commerce
COPY api/requirements.txt api/requirements.txt

# --retries/--timeout: the PyPI index has been flaky in this environment
# (truncated JSON responses on the package index); retry rather than fail the
# whole build on a transient network blip.
RUN pip install --no-cache-dir --retries 5 --timeout 60 -e ./sdk && \
    pip install --no-cache-dir --retries 5 --timeout 60 -r api/requirements.txt

COPY api/app api/app
COPY alembic.ini alembic.ini
COPY alembic alembic

EXPOSE 8000

# Apply migrations, then start the app. `api.app.main:app` mounts both the
# REST routes and the MCP streamable-HTTP transport at /mcp.
CMD ["sh", "-c", "python -m alembic upgrade head && python -m uvicorn api.app.main:app --host 0.0.0.0 --port 8000"]
