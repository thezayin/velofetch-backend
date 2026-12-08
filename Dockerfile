# syntax=docker/dockerfile:1

FROM ghcr.io/astral-sh/uv:python3.12-bookworm-slim AS builder

ENV UV_COMPILE_BYTECODE=1 \
    UV_LINK_MODE=copy \
    UV_PYTHON_DOWNLOADS=0

WORKDIR /app

# Install dependencies first for optimal Docker layer caching
COPY pyproject.toml uv.lock* ./
RUN uv sync --frozen --no-install-project --no-dev

COPY README.md ./
COPY src ./src
RUN uv sync --frozen --no-dev && uv cache clean


FROM python:3.12-slim-bookworm AS runtime

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    PATH="/app/.venv/bin:$PATH" \
    TMP_DOWNLOAD_DIR="/tmp/velofetch"

# Install ffmpeg and ca-certificates required by yt-dlp for media merging and TLS
RUN apt-get -o Acquire::Retries=3 update && apt-get -o Acquire::Retries=3 install -y --no-install-recommends \
    ffmpeg \
    ca-certificates \
    && rm -rf /var/lib/apt/lists/*

# Create non-root runtime user and shared temp directory
RUN groupadd --gid 1000 velofetch && \
    useradd --uid 1000 --gid velofetch --shell /bin/bash --create-home velofetch && \
    mkdir -p /app /tmp/velofetch && \
    chown -R velofetch:velofetch /app /tmp/velofetch

WORKDIR /app

COPY --from=denoland/deno:bin /deno /usr/local/bin/deno
COPY --from=builder --chown=velofetch:velofetch /app/.venv /app/.venv
COPY --from=builder --chown=velofetch:velofetch /app/src /app/src

USER velofetch

EXPOSE 8000 9101

CMD ["sh", "-c", "uvicorn velofetch.main:app --host 0.0.0.0 --port ${PORT:-8000} --workers 1"]
