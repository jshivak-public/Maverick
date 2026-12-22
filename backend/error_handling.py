"""Shared exception logging and frontend-safe error response helpers."""

from __future__ import annotations

import logging
import traceback


LOGGER = logging.getLogger("maverick.backend")


def log_backend_exception(context: str, error: BaseException) -> None:
    """Write a complete diagnostic to the backend log without returning it to clients."""

    frames = traceback.extract_tb(error.__traceback__)
    origin = frames[-1] if frames else None
    traceback_text = "".join(
        traceback.TracebackException.from_exception(error, capture_locals=False).format()
    ).rstrip()

    LOGGER.error(
        "%s failed\n"
        "Exception type: %s\n"
        "Source file: %s\n"
        "Function: %s\n"
        "Line number: %s\n"
        "Full stack trace:\n%s",
        context,
        type(error).__qualname__,
        origin.filename if origin else "unknown",
        origin.name if origin else "unknown",
        origin.lineno if origin else "unknown",
        traceback_text,
    )


def frontend_safe_error(message: str, code: str, **details):
    """Build an error payload containing only explicitly approved public fields."""

    payload = {
        "error": message,
        "error_code": code,
    }
    payload.update(details)
    return payload
