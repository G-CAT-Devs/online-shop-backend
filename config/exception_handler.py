import logging

from django.db import IntegrityError
from rest_framework import status
from rest_framework.response import Response
from rest_framework.views import exception_handler

logger = logging.getLogger(__name__)


def custom_exception_handler(exc, context):
    """
    Centralized API exception handler.
    Intercepts exceptions raised in DRF views, formats them into a clean JSON Response
    so that ApiRenderer can wrap them, and logs 500 errors and database constraints.
    """
    # Call REST framework's default exception handler first to handle standard DRF exceptions
    response = exception_handler(exc, context)

    if response is None:
        # Handle Database Integrity Errors (e.g., duplicate unique constraint, foreign key violation)
        if isinstance(exc, IntegrityError):
            # Database errors can contain private values; never log their message.
            logger.warning("Database constraint violation")
            return Response(
                {"detail": "Database constraint violation or conflict."},
                status=status.HTTP_409_CONFLICT,
            )

        # Exception messages and tracebacks can contain payment or delivery secrets.
        # Log only the class and return a generic message, including in DEBUG mode.
        logger.error("Unhandled API exception: %s", type(exc).__name__)
        return Response(
            {"detail": "A server error occurred. Please contact support."},
            status=status.HTTP_500_INTERNAL_SERVER_ERROR,
        )

    # For standard DRF exceptions, the response object is returned and will go
    # to the ApiRenderer to format standard {status, message, data, errors}.
    return response
