"""Minimal liveness/readiness probe for load balancers and uptime checks."""

from django.db import connection
from django.http import JsonResponse


def health(request):
    """Liveness only: proves the process serves requests. Never exposes details."""
    response = JsonResponse({"status": "ok"})
    response["Cache-Control"] = "no-store"
    return response


def ready(request):
    """Readiness: the database must answer a trivial query."""
    try:
        with connection.cursor() as cursor:
            cursor.execute("SELECT 1")
            cursor.fetchone()
    except Exception:
        response = JsonResponse({"status": "unavailable"}, status=503)
    else:
        response = JsonResponse({"status": "ok"})
    response["Cache-Control"] = "no-store"
    return response
