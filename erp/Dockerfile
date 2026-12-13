# The fictional ERP the browser agent works on. Python standard library only.
FROM python:3.12-slim

# Debian security fixes published after the base image was built.
RUN apt-get update && apt-get upgrade -y && rm -rf /var/lib/apt/lists/*

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1

WORKDIR /app
COPY main.py ./

RUN useradd --create-home --uid 1000 appuser
USER appuser

EXPOSE 8400
CMD ["python", "main.py"]
