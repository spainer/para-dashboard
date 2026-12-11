"""Contract error responses and application-level exception handlers.

The oracle is ``docs/openapi.yaml``: every error the backend returns is an
``application/problem+json`` ``Problem`` with ``Cache-Control: no-store``.
See ``docs/adr/0001-api-404s-for-undocumented-routes.md`` for the 404 and
500 decisions.
"""

from __future__ import annotations

import json
import logging
from http import HTTPStatus
from typing import Literal

from litestar import Request, Response
from litestar.exceptions import NotFoundException
from litestar.types import ExceptionHandlersMap

logger = logging.getLogger(__name__)

#: The problem codes documented in ``docs/openapi.yaml``'s ``Problem.code``
#: enum. The document is the oracle; the contract tests pin this mirror.
ProblemCode = Literal[
    "invalid_request",
    "provider_not_found",
    "note_not_found",
    "file_not_found",
    "route_not_found",
    "provider_read_failed",
    "provider_contract_error",
    "provider_unavailable",
    "provider_timeout",
    "internal_error",
]


def no_store_response(content: str, media_type: str, status_code: int = 200) -> Response:
    """Wrap a body in the API's response shape: ``no-store`` caching."""
    return Response(
        content=content,
        media_type=media_type,
        status_code=status_code,
        headers={"Cache-Control": "no-store"},
    )


def problem_response(status_code: int, code: ProblemCode, detail: str) -> Response:
    """Build a client-safe ``problem+json`` error per the REST contract.

    The ``title`` is the standard title of the HTTP status; the ``detail`` is
    a safe human-readable explanation, never raw exceptions or credentials.
    """
    body = json.dumps(
        {
            "type": "about:blank",
            "title": HTTPStatus(status_code).phrase,
            "status": status_code,
            "code": code,
            "detail": detail,
        },
        separators=(",", ":"),
    )
    return no_store_response(body, "application/problem+json", status_code)


def route_not_found_handler(request: Request, exc: NotFoundException) -> Response:
    """Undocumented routes return the documented problem 404, not framework JSON."""
    return problem_response(
        404, "route_not_found", "No documented route matches the request path."
    )


def internal_error_handler(request: Request, exc: Exception) -> Response:
    """Unexpected failures return the documented problem 500, never exception
    text. The exception itself is logged server-side."""
    logger.error(
        "Unhandled error while handling %s %s",
        request.method,
        request.url.path,
        exc_info=exc,
    )
    return problem_response(
        500, "internal_error", "The dashboard failed to handle the request."
    )


#: Handlers wired into the application. ``NotFoundException`` covers every
#: unrouted path — the backend serves only ``/api/v1``, so all of its 404s are
#: API 404s. The ``500`` status-code key applies to unexpected non-HTTP
#: failures only (Litestar resolves status-code keys for non-HTTP exceptions);
#: HTTP exceptions such as ``MethodNotAllowed`` (405) keep the framework
#: default because 405 is not a documented ``Problem.status``.
API_EXCEPTION_HANDLERS: ExceptionHandlersMap = {
    NotFoundException: route_not_found_handler,
    500: internal_error_handler,
}
