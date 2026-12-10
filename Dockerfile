# syntax=docker/dockerfile:1
# Multi-arch image for linux/amd64 and linux/arm64.
# The base image publishes both architectures; this Dockerfile does not pin one.
#
#   docker buildx build --platform linux/amd64,linux/arm64 -t travelhues-extractor:local .
#
# PyAV (the `av` module) is pinned to 16.1.0. faster-whisper 1.2.x fails to
# decode audio on av 17 and newer.

FROM python:3.12-slim-bookworm

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    PIP_DISABLE_PIP_VERSION_CHECK=1 \
    HF_HOME=/home/extractor/.cache/huggingface

RUN apt-get update \
    && apt-get install -y --no-install-recommends ffmpeg libgomp1 \
    && rm -rf /var/lib/apt/lists/*

WORKDIR /app

COPY pyproject.toml README.md ./
COPY src ./src

# Install the pin before the rest of the stack so a transitive dependency
# cannot select av>=17. pyproject.toml repeats the same pin.
RUN pip install --no-cache-dir "av==16.1.0" \
    && pip install --no-cache-dir . \
    && python -c "import av; assert av.__version__ == '16.1.0', av.__version__"

RUN useradd --create-home --uid 10001 extractor \
    && mkdir -p /home/extractor/.cache/huggingface \
    && chown -R extractor:extractor /home/extractor /app

USER extractor

ENTRYPOINT ["travelhues-extract"]
