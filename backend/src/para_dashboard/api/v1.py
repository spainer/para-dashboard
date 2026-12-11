"""Versioned REST API v1, implemented from ``docs/openapi.yaml``.

``GET /entities`` streams one result per selected Provider through the
Provider runtime (#22): the start line lists the selected Providers (including
unavailable ones), result lines follow in completion order, and the end line
carries the documented status.

Contents and item reads stay transitional until #23: the contents route
lists the selected Providers on its start line but reads nothing from them,
so it confirms neither presence nor absence and ends ``absent``; item routes
resolve a configured Provider ID to ``provider_unavailable`` (item reads are
not served yet) and an unknown ID to ``provider_not_found``.
"""

from __future__ import annotations

import asyncio
import json
from collections.abc import AsyncIterator, Sequence
from typing import Literal, get_args

from litestar import Request, Response, Router, get
from litestar.params import FromPath
from litestar.response import Stream

from para_dashboard.api.errors import no_store_response, problem_response
from para_dashboard.api.references import (
    InvalidReferenceError,
    decode_relative_path,
    decode_segment,
    encode_segment,
)
from para_dashboard.provider import Category, normalize_entity_name
from para_dashboard.runtime import (
    ActiveProvider,
    EntityListOutcome,
    ListError,
    ListedEntity,
    ProviderRuntime,
    ProviderSelection,
)

_CATEGORIES = frozenset(get_args(Category))

_PROVIDER_FILTER_DETAIL = "providerId must appear exactly once with a non-empty value."
_CATEGORY_DETAIL = "category must be one of projects, areas, resources, archives."
_ENTITY_REF_DETAIL = "entityRef must be the canonical encoding of a nonempty entity name."
_PROVIDER_ID_DETAIL = "providerId must be the canonical encoding of a Provider ID."
_RELATIVE_PATH_DETAIL = "relativePath must be one or more canonical path segments."
_UNKNOWN_PROVIDER_DETAIL = "No configured Provider matches the request."
_ITEM_READ_DETAIL = "Item reads are not served by this dashboard version."


class _InvalidProviderFilter(Exception):
    """The ``providerId`` query filter is empty or repeated."""


def _provider_filter(request: Request) -> str | None:
    """Validate the ``providerId`` query filter; ``None`` means no filter.

    The filter takes the original Provider ID with normal URL query escaping,
    never the canonical segment encoding. Raises
    :class:`_InvalidProviderFilter` for an empty or repeated value.
    """
    values = (
        request.query_params.getall("providerId")
        if "providerId" in request.query_params
        else []
    )
    if len(values) > 1 or (values and values[0] == ""):
        raise _InvalidProviderFilter
    return values[0] if values else None


def _resolved_selection(
    request: Request,
) -> tuple[tuple[ProviderSelection, ...], Response | None]:
    """Validate the ``providerId`` filter and resolve the selection.

    Returns the selected Providers in configuration order and ``None``, or
    ``None`` and a problem response: an empty or repeated filter is
    ``invalid_request``; a filter matching no configured Provider is
    ``provider_not_found``.
    """
    try:
        provider_filter = _provider_filter(request)
    except _InvalidProviderFilter:
        return (), problem_response(400, "invalid_request", _PROVIDER_FILTER_DETAIL)
    runtime: ProviderRuntime = request.app.state["provider_runtime"]
    selection = runtime.select(provider_filter)
    if provider_filter is not None and not selection:
        return (), problem_response(404, "provider_not_found", _UNKNOWN_PROVIDER_DETAIL)
    return selection, None


def _json_line(line: dict[str, object]) -> str:
    """One NDJSON stream line, LF-terminated."""
    return json.dumps(line, separators=(",", ":")) + "\n"


def _provider_summary(provider: ProviderSelection) -> dict[str, object]:
    """One Provider on a start line. An unavailable Provider omits
    ``sourceAppName``, which is unknown for it."""
    summary: dict[str, object] = {
        "id": provider.record.id,
        "displayName": provider.record.display_name,
    }
    if isinstance(provider, ActiveProvider):
        summary["sourceAppName"] = provider.source_app_name
    return summary


def _entity_line(entity: ListedEntity) -> dict[str, object]:
    """One entity on the wire: the normalized identity as ``entityRef`` and
    ``contentsUrl``, the contributing Provider's original spelling as
    ``name``."""
    entity_ref = encode_segment(entity.normalized_name)
    return {
        "category": entity.category,
        "entityRef": entity_ref,
        "name": entity.name,
        "contentsUrl": f"/api/v1/{entity.category}/{entity_ref}",
    }


def _error_line(error: ListError) -> dict[str, object]:
    """One enumeration error on the wire; ``entity`` appears only when the
    error is scoped to one logical address."""
    line: dict[str, object] = {"code": error.code, "message": error.message}
    if error.entity is not None:
        category, normalized = error.entity
        line["entity"] = {"category": category, "entityRef": encode_segment(normalized)}
    return line


def _result_line(outcome: EntityListOutcome) -> dict[str, object]:
    """One Provider's enumeration result on the wire."""
    return {
        "type": "provider",
        "providerId": outcome.provider_id,
        "status": outcome.status,
        "entities": [_entity_line(entity) for entity in outcome.entities],
        "errors": [_error_line(error) for error in outcome.errors],
    }


def _list_end_status(
    outcomes: Sequence[EntityListOutcome],
) -> Literal["success", "partial", "failed"]:
    """The list route's end status: no errors is ``success`` (including no
    Providers selected); every selected Provider failed is ``failed``; any
    other combination with errors is ``partial``."""
    if not outcomes or all(outcome.status == "success" for outcome in outcomes):
        return "success"
    if all(outcome.status == "failed" for outcome in outcomes):
        return "failed"
    return "partial"


async def _entity_stream(
    runtime: ProviderRuntime, selection: tuple[ProviderSelection, ...]
) -> AsyncIterator[str]:
    """The list stream: the start line, one result line per selected Provider
    in completion order, then the end line."""
    yield _json_line(
        {
            "type": "start",
            "providers": [_provider_summary(provider) for provider in selection],
        }
    )
    tasks = [
        asyncio.ensure_future(runtime.list_entities(provider))
        for provider in selection
    ]
    outcomes: list[EntityListOutcome] = []
    try:
        for task in asyncio.as_completed(tasks):
            outcome = await task
            outcomes.append(outcome)
            yield _json_line(_result_line(outcome))
    finally:
        # A client disconnect closes the generator mid-stream: cancel
        # whatever has not completed so no read outlives its stream.
        pending = [task for task in tasks if not task.done()]
        for task in pending:
            task.cancel()
        if pending:
            await asyncio.gather(*pending, return_exceptions=True)
    yield _json_line({"type": "end", "status": _list_end_status(outcomes)})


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


def _item_params(
    category: str, entity_ref: str, provider_id: str, relative_path: str
) -> tuple[str | None, Response | None]:
    """Validate all four item route parameters, in documented order.

    Returns the decoded Provider ID and ``None``, or ``None`` and a problem
    response.
    """
    error = _validate_entity_params(category, entity_ref)
    if error is not None:
        return None, error
    try:
        provider_id_value = decode_segment(provider_id)
    except InvalidReferenceError:
        return None, problem_response(400, "invalid_request", _PROVIDER_ID_DETAIL)
    if provider_id_value == "":
        return None, problem_response(400, "invalid_request", _PROVIDER_ID_DETAIL)
    try:
        # The path converter captures the remainder with its leading slash.
        decode_relative_path(relative_path.removeprefix("/"))
    except InvalidReferenceError:
        return None, problem_response(400, "invalid_request", _RELATIVE_PATH_DETAIL)
    return provider_id_value, None


def _item_provider_response(
    request: Request, provider_id_value: str
) -> Response:
    """Resolve the owning Provider for an item read.

    Transitional until #23: item reads are not served yet, so a configured
    Provider reports ``provider_unavailable`` and an unknown ID reports
    ``provider_not_found``.
    """
    runtime: ProviderRuntime = request.app.state["provider_runtime"]
    if runtime.find(provider_id_value) is None:
        return problem_response(404, "provider_not_found", _UNKNOWN_PROVIDER_DETAIL)
    return problem_response(503, "provider_unavailable", _ITEM_READ_DETAIL)


@get("/entities")
async def list_entities(request: Request) -> Response:
    """Stream the start line, one result per selected Provider, and the end
    line."""
    selection, error = _resolved_selection(request)
    if error is not None:
        return error
    runtime: ProviderRuntime = request.app.state["provider_runtime"]
    return Stream(
        _entity_stream(runtime, selection),
        media_type="application/x-ndjson",
        headers={"Cache-Control": "no-store"},
    )


@get("/{category:str}/{entity_ref:str}")
async def read_entity(
    request: Request,
    category: FromPath[str],
    entity_ref: FromPath[str],
) -> Response:
    """Read file metadata, note metadata, and task lists for one entity.

    Transitional until #23: the start line lists the selected Providers, but
    no Provider is read yet, so nothing confirms presence or absence and the
    read ends ``absent``.
    """
    error = _validate_entity_params(category, entity_ref)
    if error is not None:
        return error
    selection, error = _resolved_selection(request)
    if error is not None:
        return error
    body = "".join(
        _json_line(line)
        for line in (
            {
                "type": "start",
                "providers": [_provider_summary(provider) for provider in selection],
            },
            {"type": "end", "status": "absent"},
        )
    )
    return no_store_response(body, "application/x-ndjson")


@get("/{category:str}/{entity_ref:str}/files/{provider_id:str}/{relative_path:path}")
async def download_file(
    request: Request,
    category: FromPath[str],
    entity_ref: FromPath[str],
    provider_id: FromPath[str],
    relative_path: FromPath[str],
) -> Response:
    """Download one file as an attachment."""
    provider_id_value, error = _item_params(
        category, entity_ref, provider_id, relative_path
    )
    if error is not None:
        return error
    return _item_provider_response(request, provider_id_value)


@get("/{category:str}/{entity_ref:str}/notes/{provider_id:str}/{relative_path:path}")
async def read_note_body(
    request: Request,
    category: FromPath[str],
    entity_ref: FromPath[str],
    provider_id: FromPath[str],
    relative_path: FromPath[str],
) -> Response:
    """Read one note's Obsidian Markdown."""
    provider_id_value, error = _item_params(
        category, entity_ref, provider_id, relative_path
    )
    if error is not None:
        return error
    return _item_provider_response(request, provider_id_value)


v1_router = Router(
    path="/api/v1",
    route_handlers=[list_entities, read_entity, download_file, read_note_body],
)
