"""Versioned REST API v1, implemented from ``docs/openapi.yaml``.

Only the zero-Provider slice of the contract exists so far: with no Providers
configured, ``GET /entities`` streams a start line with no Providers and an
end line with ``success``, and a ``providerId`` filter is rejected as invalid
or unknown. Entity contents, note bodies, and file downloads arrive with the
Provider runtime.
"""

from __future__ import annotations

import json

from litestar import Request, Router, Response, get

PROVIDER_FILTER_DETAIL = "providerId must appear exactly once with a non-empty value."


def _problem(status_code: int, title: str, code: str, detail: str) -> Response:
    """Build a client-safe ``problem+json`` error per the REST contract."""
    body = json.dumps(
        {
            "type": "about:blank",
            "title": title,
            "status": status_code,
            "code": code,
            "detail": detail,
        },
        separators=(",", ":"),
    )
    return Response(
        content=body,
        media_type="application/problem+json",
        status_code=status_code,
        headers={"Cache-Control": "no-store"},
    )


@get("/entities")
async def list_entities(request: Request) -> Response:
    """Stream one result per selected Provider; none are configured yet."""
    filter_values = (
        request.query_params.getall("providerId")
        if "providerId" in request.query_params
        else []
    )
    if len(filter_values) > 1 or (filter_values and filter_values[0] == ""):
        return _problem(400, "Bad Request", "invalid_request", PROVIDER_FILTER_DETAIL)
    if filter_values:
        # No Provider is configured yet, so any single filter matches nothing.
        return _problem(
            404,
            "Not Found",
            "provider_not_found",
            "No configured Provider matches the providerId filter.",
        )

    body = "".join(
        json.dumps(line, separators=(",", ":")) + "\n"
        for line in (
            {"type": "start", "providers": []},
            {"type": "end", "status": "success"},
        )
    )
    return Response(
        content=body,
        media_type="application/x-ndjson",
        headers={"Cache-Control": "no-store"},
    )


v1_router = Router(path="/api/v1", route_handlers=[list_entities])