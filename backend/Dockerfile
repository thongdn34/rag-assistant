# One image for both backend processes:
#   api: uvicorn app.main:app --host 0.0.0.0 --port 8000
#   mcp: uvicorn app.mcp_main:app --host 0.0.0.0 --port 8100

# Demo sign-on (one-click accounts) is in the image only when asked for, as docker-compose.yml does. By default no
# layer of the built image holds code that signs anyone in without the identity provider (AUTH_MODE=oidc).
FROM python:3.12-slim AS source
ARG INCLUDE_DEMO_LOGIN=false
COPY app /src/app
RUN [ "$INCLUDE_DEMO_LOGIN" = true ] || rm /src/app/api/demo_auth.py

FROM python:3.12-slim

COPY --from=ghcr.io/astral-sh/uv:0.13.14 /uv /uvx /usr/local/bin/

# `upgrade` picks up Debian security fixes published after the base image was built.
RUN apt-get update \
    && apt-get upgrade -y \
    && apt-get install -y --no-install-recommends tesseract-ocr tesseract-ocr-vie tesseract-ocr-eng fonts-dejavu-core \
    && rm -rf /var/lib/apt/lists/*

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    UV_COMPILE_BYTECODE=1 \
    UV_LINK_MODE=copy \
    UV_PYTHON_DOWNLOADS=never \
    UV_PROJECT_ENVIRONMENT=/opt/venv \
    PATH="/opt/venv/bin:$PATH" \
    DATA_DIR=/data \
    PYTHONPATH=/app

WORKDIR /app

COPY pyproject.toml uv.lock .python-version ./
RUN uv sync --frozen --no-dev --no-install-project

COPY alembic.ini ./
COPY alembic ./alembic
COPY --from=source /src/app ./app
COPY scripts ./scripts

RUN useradd --create-home --uid 1000 appuser \
    && mkdir -p /data \
    && chown -R appuser:appuser /data
USER appuser

EXPOSE 8000 8100
CMD ["uvicorn", "app.main:app", "--host", "0.0.0.0", "--port", "8000"]
