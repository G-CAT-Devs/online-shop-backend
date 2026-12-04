FROM python:3.12-slim-bookworm AS builder

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    PIP_DISABLE_PIP_VERSION_CHECK=1 \
    VIRTUAL_ENV=/opt/venv \
    PATH="/opt/venv/bin:${PATH}"

RUN apt-get update \
    && apt-get install -y --no-install-recommends build-essential libpq-dev \
    && python -m venv "$VIRTUAL_ENV" \
    && rm -rf /var/lib/apt/lists/*

WORKDIR /build
COPY requirements/ ./requirements/
RUN pip install --no-cache-dir -r requirements/prod.txt

FROM python:3.12-slim-bookworm AS runtime

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    PYTHONPATH=/app \
    VIRTUAL_ENV=/opt/venv \
    PATH="/opt/venv/bin:${PATH}"

RUN apt-get update \
    && apt-get install -y --no-install-recommends dumb-init libpq5 \
    && rm -rf /var/lib/apt/lists/* \
    && groupadd --system --gid 10001 appuser \
    && useradd --system --uid 10001 --gid appuser --home-dir /app \
        --shell /usr/sbin/nologin appuser \
    && mkdir -p /app/staticfiles /app/mediafiles /app/private_tickets \
    && chown appuser:appuser /app/staticfiles /app/mediafiles /app/private_tickets \
    && chmod 0700 /app/private_tickets

WORKDIR /app
COPY --from=builder /opt/venv /opt/venv
# Application code remains root-owned and is not writable by the runtime user.
COPY . /app/
RUN chmod 0555 /app/scripts/entrypoint.sh

USER 10001:10001
EXPOSE 8000
ENTRYPOINT ["/usr/bin/dumb-init", "--", "/app/scripts/entrypoint.sh"]
