"""Versioned REST API v1, implemented from ``docs/openapi.yaml``.

Only the zero-Provider slice of the contract exists so far: with no Providers
configured, ``GET /entities`` streams a start line with no Providers and an
end line with ``success``, a contents read ends with ``absent``, and item
reads report the owning Provider as unknown. The Provider runtime (#22) fills
in the Provider selection; production reads and plugin loading are later
slices.
"""

from __future__ import annotations

import json
from typing import Literal, get_args

from litestar import Request, Response, Router, get
from litestar.params import FromPath

from para_dashboard.api.errors import no_store_response, problem_response
from para_dashboard.api.references import (
    InvalidReferenceError,
    decode_relative_path,
    decode_segment,
)
from para_dashboard.provider import Category, normalize_entity_name

_CATEGORIES = frozenset(get_args(Category))

_PROVIDER_FILTER_DETAIL = "providerId must appear exactly once with a non-empty value."
_CATEGORY_DETAIL = "category must be one of projects, areas, resources, archives."
_ENTITY_REF_DETAIL = "entityRef must be the canonical encoding of a nonempty entity name."
_PROVIDER_ID_DETAIL = "providerId must be the canonical encoding of a Provider ID."
_RELATIVE_PATH_DETAIL = "relativePath must be one or more canonical path segments."
_UNKNOWN_PROVIDER_DETAIL = "No configured Provider matches the request."


class _InvalidProviderFilter(Exception):
    """The ``providerId`` query filter is empty or repeated."""


def _provider_filter(request: Request) -> str | None:
    """Validate the ``providerId`` query filter; ``None`` means no filter.

    Raises :class:`_InvalidProviderFilter` for an empty or repeated value.
    """
    values = (
        request.query_params.getall("providerId")
        if "providerId" in request.query_params
        else []
    )
    if len(values) > 1 or (values and values[0] == ""):
        raise _InvalidProviderFilter
    return values[0] if values else None


def _selection_error(request: Request) -> Response | None:
    """Validate the ``providerId`` filter and resolve the selection.

    No Provider is configured until the Provider runtime arrives (#22), so
    the selection is always empty and any non-empty filter matches no
    Provider.
    """
    try:
        provider_filter = _provider_filter(request)
    except _InvalidProviderFilter:
        return problem_response(400, "invalid_request", _PROVIDER_FILTER_DETAIL)
    if provider_filter is not None:
        return problem_response(404, "provider_not_found", _UNKNOWN_PROVIDER_DETAIL)
    return None


def _stream(end_status: Literal["success", "absent"]) -> Response:
    """Frame the zero-Provider stream: a start line listing no Providers and
    the end line. The Provider runtime (#22) lists the selected Providers on
    the start line and adds one result line per Provider. Every line ends
    with LF."""
    lines: list[dict[str, object]] = [
        {"type": "start", "providers": []},
        {"type": "end", "status": end_status},
    ]
    body = "".join(json.dumps(line, separators=(",", ":")) + "\n" for line in lines)
    return no_store_response(body, "application/x-ndjson")


def _validate_entity_params(category: str, entity_ref: str) -> Response | None:
    """Validate the ``category`` and ``entityRef`` route parameters."""
    if category not in _CATEGORIES:
        return problem_response(400, "invalid_request", _CATEGORY_DETAIL)
    try:
        name = decode_segment(entity_ref)
    except InvalidReferenceError:
        return problem_response(400, "invalid_request", _ENTITY_REF_DETAIL)
    if normalize_entity_name(name) == "":
        return problem_response(400, "invalid_request", _ENTITY_REF_DETAIL)
    return None


def _validate_item_params(
    category: str, entity_ref: str, provider_id: str, relative_path: str
) -> Response | None:
    """Validate all four item route parameters, in documented order."""
    error = _validate_entity_params(category, entity_ref)
    if error is not None:
        return error
    try:
        provider_id_value = decode_segment(provider_id)
    except InvalidReferenceError:
        return problem_response(400, "invalid_request", _PROVIDER_ID_DETAIL)
    if provider_id_value == "":
        return problem_response(400, "invalid_request", _PROVIDER_ID_DETAIL)
    try:
        # The path converter captures the remainder with its leading slash.
        decode_relative_path(relative_path.removeprefix("/"))
    except InvalidReferenceError:
        return problem_response(400, "invalid_request", _RELATIVE_PATH_DETAIL)
    return None


@get("/entities")
async def list_entities(request: Request) -> Response:
    """Stream one result per selected Provider; none are configured yet."""
    error = _selection_error(request)
    if error is not None:
        return error
    return _stream("success")


@get("/{category:str}/{entity_ref:str}")
async def read_entity(
    request: Request,
    category: FromPath[str],
    entity_ref: FromPath[str],
) -> Response:
    """Read file metadata, note metadata, and task lists for one entity."""
    error = _validate_entity_params(category, entity_ref)
    if error is not None:
        return error
    error = _selection_error(request)
    if error is not None:
        return error
    # With no Providers selected, nothing confirms the entity: absent.
    return _stream("absent")


@get("/{category:str}/{entity_ref:str}/files/{provider_id:str}/{relative_path:path}")
async def download_file(
    category: FromPath[str],
    entity_ref: FromPath[str],
    provider_id: FromPath[str],
    relative_path: FromPath[str],
) -> Response:
    """Download one file as an attachment."""
    error = _validate_item_params(category, entity_ref, provider_id, relative_path)
    if error is not None:
        return error
    # No Provider is configured, so the owning Provider is unknown.
    return problem_response(404, "provider_not_found", _UNKNOWN_PROVIDER_DETAIL)


@get("/{category:str}/{entity_ref:str}/notes/{provider_id:str}/{relative_path:path}")
async def read_note_body(
    category: FromPath[str],
    entity_ref: FromPath[str],
    provider_id: FromPath[str],
    relative_path: FromPath[str],
) -> Response:
    """Read one note's Obsidian Markdown."""
    error = _validate_item_params(category, entity_ref, provider_id, relative_path)
    if error is not None:
        return error
    # No Provider is configured, so the owning Provider is unknown.
    return problem_response(404, "provider_not_found", _UNKNOWN_PROVIDER_DETAIL)


v1_router = Router(
    path="/api/v1",
    route_handlers=[list_entities, read_entity, download_file, read_note_body],
)
