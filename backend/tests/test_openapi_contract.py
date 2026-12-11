"""Schema-driven contract tests against ``docs/openapi.yaml``.

The OpenAPI document is the oracle for the REST contract. These tests
validate the bytes the backend actually returns against the document's
schemas — resolving ``$ref``s against the document root — and pin that every
status the backend produces is documented for its operation. The 200 bodies
of contents reads, note reads, and file downloads are validated with the
sample Provider configured (#23); the folder-backed Providers that serve
item reads for real arrive with #24–#25.
"""

from __future__ import annotations

import json
from http import HTTPStatus
from pathlib import Path
from typing import Any, get_args

import pytest
import yaml
from jsonschema import Draft202012Validator
from jsonschema.exceptions import ValidationError
from litestar.testing import TestClient

from ndjson import ndjson_lines
from para_dashboard.api.errors import ProblemCode
from para_dashboard.app import create_app

OPENAPI: dict[str, Any] = yaml.safe_load(
    (Path(__file__).resolve().parents[2] / "docs" / "openapi.yaml").read_text(
        encoding="utf-8"
    )
)

#: Resolved targets by ``$ref`` pointer, and resolved copies of every source
#: container by identity, so cyclic references (``Task`` children reference
#: ``Task``) resolve to the same object and re-resolving is safe. Storing the
#: source node keeps it alive, so its identity cannot be reused.
_REF_MEMO: dict[str, dict[str, Any]] = {}
_NODE_MEMO: dict[int, tuple[Any, Any]] = {}


def _pointer(ref: str) -> Any:
    """Resolve a local ``#/...`` JSON pointer against the OpenAPI document."""
    node = OPENAPI
    for part in ref.removeprefix("#/").split("/"):
        node = node[part.replace("~1", "/").replace("~0", "~")]
    return node


def _resolve(node: Any) -> Any:
    """Return a copy of ``node`` with every local ``$ref`` inlined.

    A ``$ref`` node resolves to its target's resolved copy, so cycles
    through the document resolve to shared objects instead of recursing.
    """
    if isinstance(node, list):
        memo = _NODE_MEMO.get(id(node))
        if memo is not None and memo[0] is node:
            return memo[1]
        resolved: list[Any] = []
        _NODE_MEMO[id(node)] = (node, resolved)
        for item in node:
            resolved.append(_resolve(item))
        return resolved
    if not isinstance(node, dict):
        return node
    if "$ref" in node:
        ref = node["$ref"]
        if ref not in _REF_MEMO:
            target = _resolve(_pointer(ref))
            assert isinstance(target, dict), ref
            _REF_MEMO[ref] = target
        return _REF_MEMO[ref]
    memo = _NODE_MEMO.get(id(node))
    if memo is not None and memo[0] is node:
        return memo[1]
    resolved_dict: dict[str, Any] = {}
    _NODE_MEMO[id(node)] = (node, resolved_dict)
    for key, value in node.items():
        resolved_dict[key] = _resolve(value)
    return resolved_dict


def _validate(instance: Any, schema: Any) -> None:
    """Validate against an OpenAPI subschema, resolving its ``$ref``s."""
    Draft202012Validator(_resolve(schema)).validate(instance)


def test_item_schema_rejects_undocumented_lines() -> None:
    """The schema oracle bites: an undocumented line type is rejected."""
    item_schema = _pointer(
        "#/paths/~1entities/get/responses/200/content/"
        "application~1x-ndjson/itemSchema"
    )
    with pytest.raises(ValidationError):
        _validate({"type": "bogus"}, item_schema)


def test_problem_responses_validate_against_the_problem_schema() -> None:
    """Every error body is a ``Problem`` with the standard title and status."""
    problem_schema = _pointer("#/components/schemas/Problem")
    cases = [
        ("/api/v1/entities?providerId=", 400),
        ("/api/v1/entities?providerId=obsidian", 404),
        ("/api/v1/projects/~!!/files/p/a.pdf", 400),
        ("/api/v1/projects/Travel/files/obsidian/a.pdf", 404),
        ("/api/v1/nope", 404),
        ("/api/nope", 404),
    ]
    with TestClient(create_app()) as client:
        for url, status in cases:
            response = client.get(url)

            assert response.status_code == status, url
            assert response.headers["cache-control"] == "no-store", url
            assert response.headers["content-type"].startswith(
                "application/problem+json"
            ), url
            body = response.json()
            _validate(body, problem_schema)
            assert body["status"] == status, url
            assert body["title"] == HTTPStatus(status).phrase, url


def test_route_not_found_component_documents_the_catch_all_shape() -> None:
    """The catch-all problem 404 is documented (ADR 0001)."""
    component = _resolve(_pointer("#/components/responses/RouteNotFound"))
    schema = component["content"]["application/problem+json"]["schema"]
    _validate(
        {
            "type": "about:blank",
            "title": "Not Found",
            "status": 404,
            "code": "route_not_found",
        },
        schema,
    )


def test_problem_status_enum_excludes_405() -> None:
    """ADR 0001: Method Not Allowed keeps the framework default because 405
    is not a documented ``Problem.status``."""
    status_enum = _pointer("#/components/schemas/Problem")["properties"]["status"][
        "enum"
    ]
    assert 405 not in status_enum


def test_problem_code_mirror_matches_the_document_enum() -> None:
    """The ``ProblemCode`` mirror names exactly the document's ``code`` enum."""
    code_enum = _pointer("#/components/schemas/Problem")["properties"]["code"]["enum"]
    assert sorted(get_args(ProblemCode)) == sorted(code_enum)


def test_entity_stream_lines_validate_against_the_documented_item_schema() -> None:
    """Each ``/entities`` line matches the operation's documented item schema."""
    item_schema = _pointer(
        "#/paths/~1entities/get/responses/200/content/"
        "application~1x-ndjson/itemSchema"
    )
    with TestClient(create_app()) as client:
        response = client.get("/api/v1/entities")

    assert response.status_code == 200
    assert response.headers["cache-control"] == "no-store"
    assert response.headers["content-type"].startswith("application/x-ndjson")
    lines = ndjson_lines(response.text)
    for line in lines:
        _validate(line, item_schema)
    # With no Providers selected, the stream is start + end with success and
    # never emits `absent`.
    assert lines[0]["type"] == "start"
    assert lines[0]["providers"] == []
    assert lines[-1] == {"type": "end", "status": "success"}


def test_contents_stream_lines_validate_and_end_absent() -> None:
    """Each contents line matches the documented item schema; with no
    Providers, the read ends ``absent``."""
    item_schema = _pointer(
        "#/paths/~1{category}~1{entityRef}/get/responses/200/content/"
        "application~1x-ndjson/itemSchema"
    )
    with TestClient(create_app()) as client:
        response = client.get("/api/v1/projects/Travel")

    assert response.status_code == 200
    assert response.headers["cache-control"] == "no-store"
    lines = ndjson_lines(response.text)
    for line in lines:
        _validate(line, item_schema)
    assert lines[0]["type"] == "start"
    assert lines[0]["providers"] == []
    assert lines[-1] == {"type": "end", "status": "absent"}


def test_contents_and_item_read_bodies_validate_with_a_provider_configured(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """With the sample Provider configured, every contents line matches the
    operation's documented item schema, the note body is the documented
    ``NoteBody``, and the file download carries the documented attachment
    headers."""
    monkeypatch.setenv(
        "PARA_PROVIDERS",
        json.dumps(
            [
                {
                    "id": "alpha",
                    "displayName": "Alpha",
                    "plugin": "sample",
                    "settings": {"variant": "alpha"},
                }
            ]
        ),
    )
    contents_schema = _pointer(
        "#/paths/~1{category}~1{entityRef}/get/responses/200/content/"
        "application~1x-ndjson/itemSchema"
    )
    with TestClient(create_app()) as client:
        contents = client.get("/api/v1/projects/travel")
        assert contents.status_code == 200
        assert contents.headers["cache-control"] == "no-store"
        lines = ndjson_lines(contents.text)
        for line in lines:
            _validate(line, contents_schema)
        assert lines[-1] == {"type": "end", "status": "success"}

        note = client.get("/api/v1/projects/travel/notes/alpha/Notes/Index.md")
        assert note.status_code == 200
        assert note.headers["cache-control"] == "no-store"
        _validate(note.json(), _pointer("#/components/schemas/NoteBody"))

        download = client.get(
            "/api/v1/projects/travel/files/alpha/Files/Checklist.pdf"
        )
        assert download.status_code == 200
        assert download.headers["cache-control"] == "no-store"
        disposition = download.headers["content-disposition"]
        assert disposition.startswith("attachment; filename=")
        # The documented size is the exact byte count of the transfer.
        assert download.headers["content-length"] == str(len(download.content))


def test_produced_statuses_are_documented_for_each_operation() -> None:
    """Every status the backend produces for a documented route is documented
    for that operation."""
    cases = [
        ("/api/v1/entities", "/entities", "get", 200),
        ("/api/v1/entities?providerId=", "/entities", "get", 400),
        ("/api/v1/entities?providerId=x", "/entities", "get", 404),
        ("/api/v1/projects/Travel", "/{category}/{entityRef}", "get", 200),
        ("/api/v1/bogus/Travel", "/{category}/{entityRef}", "get", 400),
        (
            "/api/v1/projects/Travel/files/p/a.pdf",
            "/{category}/{entityRef}/files/{providerId}/{relativePath}",
            "get",
            404,
        ),
        (
            "/api/v1/projects/Travel/notes/p/a.md",
            "/{category}/{entityRef}/notes/{providerId}/{relativePath}",
            "get",
            404,
        ),
    ]
    with TestClient(create_app()) as client:
        for url, template, method, status in cases:
            response = client.get(url)

            assert response.status_code == status, url
            responses = OPENAPI["paths"][template][method]["responses"]
            assert str(status) in responses, url


def test_every_documented_response_requires_no_store() -> None:
    """The document's global rule: responses use ``Cache-Control: no-store``."""
    for path_item in OPENAPI["paths"].values():
        for operation in path_item.values():
            if not isinstance(operation, dict) or "responses" not in operation:
                continue
            for response in operation["responses"].values():
                response = _resolve(response)
                header = response["headers"]["Cache-Control"]
                assert header["required"] is True
                assert header["schema"] == {"type": "string", "const": "no-store"}
