# syntax=docker/dockerfile:1
FROM python:3.12-slim AS builder

ENV PIP_DISABLE_PIP_VERSION_CHECK=1 \
    PIP_NO_CACHE_DIR=1 \
    PYTHONDONTWRITEBYTECODE=1

WORKDIR /build
COPY requirements.lock .
RUN pip install --prefix=/install --no-warn-script-location \
    --require-hashes -r requirements.lock

FROM python:3.12-slim

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    PYTHONPATH=/app

RUN groupadd --gid 10001 app \
    && useradd --uid 10001 --gid app --no-create-home --shell /usr/sbin/nologin app \
    && mkdir -p /data \
    && chown 10001:10001 /data

COPY --from=builder /install /usr/local

WORKDIR /app
COPY app /app/app
COPY ainetctl /app/ainetctl
RUN chmod 0555 /app/ainetctl

USER 10001:10001
EXPOSE 8080

ENTRYPOINT ["/usr/local/bin/python", "-m", "uvicorn", "app.main:app", \
            "--host", "0.0.0.0", "--port", "8080", "--workers", "1", \
            "--no-access-log"]
