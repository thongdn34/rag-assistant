# faster-whisper speech-to-text service, CPU only (linux/arm64 and linux/amd64). Optional: compose profile
# `transcription`. The model is downloaded into the HF_HOME volume at first start.
FROM python:3.12-slim AS runtime

COPY --from=ghcr.io/astral-sh/uv:0.13.14 /uv /uvx /usr/local/bin/

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    UV_COMPILE_BYTECODE=1 \
    UV_LINK_MODE=copy \
    UV_PYTHON_DOWNLOADS=never \
    UV_PROJECT_ENVIRONMENT=/opt/venv \
    PATH="/opt/venv/bin:$PATH" \
    HF_HOME=/models/hf \
    HF_HUB_DISABLE_TELEMETRY=1 \
    ORT_DISABLE_TELEMETRY=1

# Debian security fixes published after the base image was built.
RUN apt-get update && apt-get upgrade -y && rm -rf /var/lib/apt/lists/*

WORKDIR /app
COPY pyproject.toml uv.lock .python-version ./
RUN uv sync --frozen --no-dev --no-install-project
COPY main.py ./

RUN useradd --create-home --uid 1000 appuser \
    && mkdir -p /models/hf \
    && chown -R appuser:appuser /models

# `make test-transcriber`: the decoder against damaged and hostile files, in this image, without a network.
FROM runtime AS test
RUN uv sync --frozen --no-install-project
COPY tests ./tests
USER appuser
CMD ["pytest", "-q", "-p", "no:cacheprovider"]

FROM runtime AS service
USER appuser
EXPOSE 8300
CMD ["uvicorn", "main:app", "--host", "0.0.0.0", "--port", "8300"]
