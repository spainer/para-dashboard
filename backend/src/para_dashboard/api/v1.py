"""Versioned REST API v1, implemented from ``docs/openapi.yaml``.

``GET /entities`` streams one result per selected Provider through the
Provider runtime (#22): the start line lists the selected Providers (including
unavailable ones), result lines follow in completion order, and the end line
carries the documented status.

``GET /{category}/{entityRef}`` reads one entity's contents from every
selected Provider (#23), including Providers that did not list it: each
result line carries the documented contents shape in completion order, and
the end line reports success, partial, failed, or confirmed absence. Note
bodies and file contents are not read here.

File downloads and note bodies read only the owning Provider (#23) and map
every Provider failure code to its documented status.
"""

from __future__ import annotations

import asyncio
import json
from collections.abc import AsyncIterator, Sequence
from typing import Literal, NamedTuple, get_args
from urllib.parse import quote

from litestar import Request, Response, Router, get
from litestar.background_tasks import BackgroundTask
from litestar.params import FromPath
from litestar.response import Stream

from para_dashboard.api.errors import no_store_response, problem_response
from para_dashboard.api.references import (
    InvalidReferenceError,
    decode_relative_path,
    decode_segment,
    encode_relative_path,
    encode_segment,
)
from para_dashboard.provider import (
    Category,
    EntityKey,
    File,
    Item,
    Note,
    Task,
    TaskList,
    normalize_entity_name,
)
from para_dashboard.runtime import (
    ActiveProvider,
    ContentsError,
    ContentsOutcome,
    EntityListOutcome,
    IssueCode,
    ListError,
    ListedEntity,
    ProviderRuntime,
    ProviderSelection,
    ReadError,
)

_CATEGORIES = frozenset(get_args(Category))

_PROVIDER_FILTER_DETAIL = "providerId must appear exactly once with a non-empty value."
_CATEGORY_DETAIL = "category must be one of projects, areas, resources, archives."
_ENTITY_REF_DETAIL = "entityRef must be the canonical encoding of a nonempty entity name."
_PROVIDER_ID_DETAIL = "providerId must be the canonical encoding of a Provider ID."
_RELATIVE_PATH_DETAIL = "relativePath must be one or more canonical path segments."
_UNKNOWN_PROVIDER_DETAIL = "No configured Provider matches the request."
_FILE_NOT_FOUND_DETAIL = "The owning Provider confirmed the file does not exist."
_NOTE_NOT_FOUND_DETAIL = "The owning Provider confirmed the note does not exist."

#: The documented HTTP status per Provider failure code on an item route:
#: 502 carries both a failed read and a contract violation, 503 the
#: unavailable Provider, 504 the timeout.
_ITEM_FAILURE_STATUSES: dict[IssueCode, int] = {
    "provider_read_failed": 502,
    "provider_contract_error": 502,
    "provider_unavailable": 503,
    "provider_timeout": 504,
}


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


def _validate_entity_params(category: str, entity_ref: str) -> tuple[str | None, Response | None]:
    """Validate the ``category`` and ``entityRef`` route parameters.

    Returns the decoded entity name and ``None``, or ``None`` and a problem
    response.
    """
    if category not in _CATEGORIES:
        return None, problem_response(400, "invalid_request", _CATEGORY_DETAIL)
    try:
        name = decode_segment(entity_ref)
    except InvalidReferenceError:
        return None, problem_response(400, "invalid_request", _ENTITY_REF_DETAIL)
    if normalize_entity_name(name) == "":
        return None, problem_response(400, "invalid_request", _ENTITY_REF_DETAIL)
    return name, None


def _item_fields(item: Item) -> dict[str, object]:
    """The shared ``Item`` fields on the wire; the optional fields appear
    only when the Provider reported them."""
    fields: dict[str, object] = {
        "title": item.title,
        "relativePath": item.relative_path,
    }
    if item.source_url is not None:
        fields["sourceUrl"] = item.source_url
    if item.created_at is not None:
        fields["createdAt"] = item.created_at.isoformat()
    if item.last_modified_at is not None:
        fields["lastModifiedAt"] = item.last_modified_at.isoformat()
    return fields


def _file_line(file: File, download_url: str) -> dict[str, object]:
    """One contents file on the wire."""
    line = _item_fields(file)
    line["downloadUrl"] = download_url
    if file.size_bytes is not None:
        line["sizeBytes"] = file.size_bytes
    if file.mime_type is not None:
        line["mimeType"] = file.mime_type
    return line


def _note_line(note: Note, body_url: str) -> dict[str, object]:
    """One contents note on the wire."""
    return {**_item_fields(note), "bodyUrl": body_url}


def _task_line(task: Task) -> dict[str, object]:
    """One task on the wire, recursing into its children."""
    line = _item_fields(task)
    line["status"] = task.status
    if task.due_date is not None:
        line["dueDate"] = task.due_date.isoformat()
    line["children"] = [_task_line(child) for child in task.children]
    return line


def _task_list_line(task_list: TaskList) -> dict[str, object]:
    """One task list on the wire."""
    return {
        "name": task_list.name,
        "tasks": [_task_line(task) for task in task_list.tasks],
    }


def _contents_error_line(error: ContentsError) -> dict[str, object]:
    """One contents error on the wire; ``section`` appears only when the
    error is scoped to one content kind."""
    line: dict[str, object] = {"code": error.code, "message": error.message}
    if error.section is not None:
        line["section"] = error.section
    return line


def _contents_result_line(
    outcome: ContentsOutcome, category: str, entity_ref: str
) -> dict[str, object]:
    """One Provider's contents result on the wire. Item URLs address the
    owning Provider by the canonical encoding of its ID and the item by the
    canonical encoding of its relative path."""
    provider_ref = encode_segment(outcome.provider_id)
    base = f"/api/v1/{category}/{entity_ref}"
    return {
        "type": "provider",
        "providerId": outcome.provider_id,
        "status": outcome.status,
        "files": [
            _file_line(
                file,
                f"{base}/files/{provider_ref}/{encode_relative_path(file.relative_path)}",
            )
            for file in outcome.files
        ],
        "notes": [
            _note_line(
                note,
                f"{base}/notes/{provider_ref}/{encode_relative_path(note.relative_path)}",
            )
            for note in outcome.notes
        ],
        "taskLists": [_task_list_line(task_list) for task_list in outcome.task_lists],
        "errors": [_contents_error_line(error) for error in outcome.errors],
    }


def _contents_end_status(
    outcomes: Sequence[ContentsOutcome],
) -> Literal["success", "partial", "failed", "absent"]:
    """The contents route's end status: no Providers is ``absent``; every
    selected Provider failed is ``failed``; any Provider error is
    ``partial`` — including when every other Provider confirmed absence;
    otherwise ``success`` when any Provider reported the entity (even if
    empty) and ``absent`` when all confirmed absence."""
    if not outcomes:
        return "absent"
    if all(outcome.status == "failed" for outcome in outcomes):
        return "failed"
    if any(outcome.status in ("failed", "partial") for outcome in outcomes):
        return "partial"
    if any(outcome.status == "success" for outcome in outcomes):
        return "success"
    return "absent"


async def _contents_stream(
    runtime: ProviderRuntime,
    selection: tuple[ProviderSelection, ...],
    category: str,
    entity_ref: str,
    entity_name: str,
) -> AsyncIterator[str]:
    """The contents stream: the start line, one result line per selected
    Provider in completion order, then the end line. Every selected Provider
    is read fresh, including Providers that did not list the entity."""
    yield _json_line(
        {
            "type": "start",
            "providers": [_provider_summary(provider) for provider in selection],
        }
    )
    entity: EntityKey = (category, entity_name)
    tasks = [
        asyncio.ensure_future(runtime.read_entity(provider, entity))
        for provider in selection
    ]
    outcomes: list[ContentsOutcome] = []
    try:
        for task in asyncio.as_completed(tasks):
            outcome = await task
            outcomes.append(outcome)
            yield _json_line(_contents_result_line(outcome, category, entity_ref))
    finally:
        # A client disconnect closes the generator mid-stream: cancel
        # whatever has not completed so no read outlives its stream.
        pending = [task for task in tasks if not task.done()]
        for task in pending:
            task.cancel()
        if pending:
            await asyncio.gather(*pending, return_exceptions=True)
    yield _json_line({"type": "end", "status": _contents_end_status(outcomes)})


class _ItemParams(NamedTuple):
    """The decoded parameters of an item route, or ``None`` values and a
    problem response when validation failed."""

    provider_id: str | None
    entity_name: str | None
    relative_path: str | None
    error: Response | None


def _item_params(
    category: str, entity_ref: str, provider_id: str, relative_path: str
) -> _ItemParams:
    """Validate all four item route parameters, in documented order.

    Returns the decoded Provider ID, entity name, and relative path with a
    ``None`` error, or ``None`` values and a problem response. The entity
    name reaches the runtime as decoded: Providers normalize per the
    contract, and the request's ``entityRef`` is already canonical.
    """
    entity_name, error = _validate_entity_params(category, entity_ref)
    if error is not None:
        return _ItemParams(None, None, None, error)
    try:
        provider_id_value = decode_segment(provider_id)
    except InvalidReferenceError:
        return _ItemParams(
            None, None, None, problem_response(400, "invalid_request", _PROVIDER_ID_DETAIL)
        )
    if provider_id_value == "":
        return _ItemParams(
            None, None, None, problem_response(400, "invalid_request", _PROVIDER_ID_DETAIL)
        )
    try:
        # The path converter captures the remainder with its leading slash.
        relative_path_value = decode_relative_path(relative_path.removeprefix("/"))
    except InvalidReferenceError:
        return _ItemParams(
            None, None, None, problem_response(400, "invalid_request", _RELATIVE_PATH_DETAIL)
        )
    return _ItemParams(provider_id_value, entity_name, relative_path_value, None)


def _item_provider(
    request: Request, provider_id_value: str
) -> tuple[ProviderSelection | None, Response | None]:
    """Resolve the owning Provider for an item read: the configured Provider
    with this ID, or a ``provider_not_found`` problem."""
    runtime: ProviderRuntime = request.app.state["provider_runtime"]
    selection = runtime.select(provider_id_value)
    if not selection:
        return None, problem_response(404, "provider_not_found", _UNKNOWN_PROVIDER_DETAIL)
    return selection[0], None


def _item_failure_response(errors: tuple[ReadError, ...]) -> Response:
    """The documented problem response for a failed item read. A failed
    outcome carries exactly one error; its code selects the status."""
    (error,) = errors
    return problem_response(_ITEM_FAILURE_STATUSES[error.code], error.code, error.message)


def _content_disposition(filename: str) -> str:
    """An attachment disposition with a safely encoded filename (RFC 6266).

    A printable-ASCII filename without quotes or backslashes uses the simple
    ``filename`` form; any other filename falls back to underscores in the
    ``filename`` parameter for clients that ignore the UTF-8 ``filename*``
    form, which carries the percent-encoded original.
    """

    def _safe(char: str) -> bool:
        return 0x20 <= ord(char) <= 0x7E and char not in '"\\'

    if filename and all(_safe(char) for char in filename):
        return f'attachment; filename="{filename}"'
    fallback = "".join(char if _safe(char) else "_" for char in filename)
    return f"attachment; filename=\"{fallback}\"; filename*=UTF-8''{quote(filename, safe='')}"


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

    Every selected Provider is read fresh on open, including Providers that
    did not list the entity; note bodies and file contents are not read.
    """
    entity_name, error = _validate_entity_params(category, entity_ref)
    if error is not None:
        return error
    selection, error = _resolved_selection(request)
    if error is not None:
        return error
    # Item URLs address the entity by the canonical encoding of its
    # normalized name — the same ``entityRef`` the list stream emits.
    canonical_ref = encode_segment(normalize_entity_name(entity_name))
    runtime: ProviderRuntime = request.app.state["provider_runtime"]
    return Stream(
        _contents_stream(runtime, selection, category, canonical_ref, entity_name),
        media_type="application/x-ndjson",
        headers={"Cache-Control": "no-store"},
    )


@get("/{category:str}/{entity_ref:str}/files/{provider_id:str}/{relative_path:path}")
async def download_file(
    request: Request,
    category: FromPath[str],
    entity_ref: FromPath[str],
    provider_id: FromPath[str],
    relative_path: FromPath[str],
) -> Response:
    """Download one file as an attachment."""
    params = _item_params(category, entity_ref, provider_id, relative_path)
    if params.error is not None:
        return params.error
    provider, error = _item_provider(request, params.provider_id)
    if error is not None:
        return error
    runtime: ProviderRuntime = request.app.state["provider_runtime"]
    outcome = await runtime.open_file(
        provider, (category, params.entity_name), params.relative_path
    )
    if outcome.status == "absent":
        return problem_response(404, "file_not_found", _FILE_NOT_FOUND_DETAIL)
    if outcome.status == "failed":
        return _item_failure_response(outcome.errors)
    download = outcome.download
    if download is None:  # pragma: no cover - a success outcome always carries one
        raise RuntimeError("file read succeeded without a download")
    headers: dict[str, str] = {
        "Cache-Control": "no-store",
        "Content-Disposition": _content_disposition(download.filename),
    }
    if download.size_bytes is not None:
        headers["Content-Length"] = str(download.size_bytes)
    return Stream(
        download.chunks,
        media_type=download.mime_type or "application/octet-stream",
        headers=headers,
        # The response lifecycle owns termination too: a disconnect ends the
        # transfer, and the background task exits the Provider's context
        # exactly once (the runtime's handle is idempotent).
        background=BackgroundTask(outcome.terminate),
    )


@get("/{category:str}/{entity_ref:str}/notes/{provider_id:str}/{relative_path:path}")
async def read_note_body(
    request: Request,
    category: FromPath[str],
    entity_ref: FromPath[str],
    provider_id: FromPath[str],
    relative_path: FromPath[str],
) -> Response:
    """Read one note's Obsidian Markdown."""
    params = _item_params(category, entity_ref, provider_id, relative_path)
    if params.error is not None:
        return params.error
    provider, error = _item_provider(request, params.provider_id)
    if error is not None:
        return error
    runtime: ProviderRuntime = request.app.state["provider_runtime"]
    outcome = await runtime.read_note(
        provider, (category, params.entity_name), params.relative_path
    )
    if outcome.status == "absent":
        return problem_response(404, "note_not_found", _NOTE_NOT_FOUND_DETAIL)
    if outcome.status == "failed":
        return _item_failure_response(outcome.errors)
    if outcome.markdown is None:  # pragma: no cover - a success outcome always carries one
        raise RuntimeError("note read succeeded without a body")
    return no_store_response(
        json.dumps({"markdown": outcome.markdown}, separators=(",", ":")),
        "application/json",
    )


v1_router = Router(
    path="/api/v1",
    route_handlers=[list_entities, read_entity, download_file, read_note_body],
)