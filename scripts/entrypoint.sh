#!/bin/sh
set -eu

# One-off commands are passed through unchanged. Migrations and collectstatic
# are deliberately separate operator steps, never implicit container startup.
if [ "$#" -gt 0 ]; then
    exec "$@"
fi

exec gunicorn "${GUNICORN_APP:-config.wsgi:application}" \
    --bind "${DJANGO_BIND_ADDRESS:-0.0.0.0:8000}" \
    --workers "${GUNICORN_WORKERS:-3}" \
    --timeout "${GUNICORN_TIMEOUT:-60}" \
    --access-logfile - \
    --access-logformat '%(h)s - - %(t)s "%(m)s %(U)s %(H)s" %(s)s %(b)s' \
    --error-logfile - \
    --log-level "${GUNICORN_LOG_LEVEL:-info}"
