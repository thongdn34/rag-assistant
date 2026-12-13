# Browser agent: Playwright + headless Chromium. It opens web pages it does not control, so it gets no
# secrets beyond the ERP login and its grant key, and compose gives it no route to the internet.
FROM python:3.12-slim AS runtime

COPY --from=ghcr.io/astral-sh/uv:0.13.14 /uv /uvx /usr/local/bin/

# Debian security fixes published after the base image was built; libatomic1 is needed by Playwright's Node.
RUN apt-get update && apt-get upgrade -y && apt-get install -y --no-install-recommends libatomic1 \
    && rm -rf /var/lib/apt/lists/*

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    UV_COMPILE_BYTECODE=1 \
    UV_LINK_MODE=copy \
    UV_PYTHON_DOWNLOADS=never \
    UV_PROJECT_ENVIRONMENT=/opt/venv \
    PATH="/opt/venv/bin:$PATH" \
    PLAYWRIGHT_BROWSERS_PATH=/opt/browsers

WORKDIR /app
COPY pyproject.toml uv.lock .python-version ./
# Only the headless shell, plus a font with Vietnamese glyphs for the screenshots.
RUN uv sync --frozen --no-dev --no-install-project \
    && playwright install --with-deps --only-shell chromium \
    && apt-get install -y --no-install-recommends fonts-dejavu-core \
    && rm -rf /var/lib/apt/lists/*
COPY guard.py proxy.py driver.py main.py ./

RUN useradd --create-home --uid 1000 appuser

# `make test-browser`: the guard, proxy and driver against hostile pages, in this image, without a network.
FROM runtime AS test
RUN uv sync --frozen --no-install-project
COPY tests ./tests
USER appuser
CMD ["pytest", "-q", "-p", "no:cacheprovider"]

FROM runtime AS service
USER appuser
EXPOSE 8500
CMD ["uvicorn", "--factory", "main:app_from_env", "--host", "0.0.0.0", "--port", "8500"]
