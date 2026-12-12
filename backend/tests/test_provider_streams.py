"""HTTP-boundary tests for Provider-driven streams (Seam A of issue #22).

These tests drive ``create_app()`` through real HTTP with the real sample
Provider plugin (``providers/sample``) installed through its entry point, so
deployment configuration, plugin loading, activation, enumeration, and stream
serialization are exercised together exactly as a deployment runs them. The
runtime module's own behaviors are pinned in ``test_provider_runtime.py``.

Every test configures Providers through ``PARA_PROVIDERS`` (the conftest
fixture keeps the environment clean beforehand); the zero-Provider default is
covered in ``test_v1_api.py`` and must stay green.
"""

from __future__ import annotations

import json
import logging
import re
from collections.abc import Iterator
from typing import Any

import pytest
from litestar import Litestar
from litestar.exceptions import LitestarException
from litestar.testing import TestClient

from ndjson import ndjson_lines
from para_dashboard.api.references import decode_segment, encode_segment
from para_dashboard.app import create_app
from para_dashboard.provider import normalize_entity_name
from para_dashboard.runtime import ActiveProvider, ProviderConfigError


# --------------------------------------------------------------------------
# Helpers.
# --------------------------------------------------------------------------


def _record(
    record_id: str = "alpha",
    *,
    variant: str = "alpha",
    plugin: str = "sample",
    **extra: Any,
) -> dict[str, Any]:
    """One deployment record; ``variant`` selects the sample's dataset."""
    record: dict[str, Any] = {
        "id": record_id,
        "displayName": record_id.title(),
        "plugin": plugin,
        "settings": {"variant": variant},
    }
    record.update(extra)
    return record


def _app(monkeypatch: pytest.MonkeyPatch, *records: dict[str, Any], **env: str) -> Litestar:
    """Build the app with the given deployment configuration."""
    if records:
        monkeypatch.setenv("PARA_PROVIDERS", json.dumps(list(records)))
    for name, value in env.items():
        monkeypatch.setenv(name, value)
    return create_app()


def _stream(client: TestClient, url: str) -> list[dict[str, Any]]:
    """GET url and return the parsed NDJSON stream (200, no-store, LF lines)."""
    response = client.get(url)
    assert response.status_code == 200
    assert response.headers["cache-control"] == "no-store"
    assert response.headers["content-type"].startswith("application/x-ndjson")
    return ndjson_lines(response.text)


def _results(lines: list[dict[str, Any]]) -> list[dict[str, Any]]:
    return [line for line in lines if line["type"] == "provider"]


def _result(lines: list[dict[str, Any]], provider_id: str) -> dict[str, Any]:
    matches = [
        line
        for line in lines
        if line.get("type") == "provider" and line.get("providerId") == provider_id
    ]
    assert len(matches) == 1, f"exactly one result for {provider_id!r}"
    return matches[0]


def _problem(client: TestClient, url: str) -> dict[str, Any]:
    response = client.get(url)
    assert response.headers["cache-control"] == "no-store"
    assert response.headers["content-type"].startswith("application/problem+json")
    return response.json()


class _RecordCollector(logging.Handler):
    """Collect formatted messages from the runtime logger directly.

    Litestar replaces the root logger's handlers when the app is created,
    which evicts pytest's caplog handler; a handler on the runtime logger
    itself captures the records regardless (the logger keeps no handlers of
    its own and propagates, so only root-level capture is disrupted).
    """

    def __init__(self) -> None:
        super().__init__(level=logging.WARNING)
        self.messages: list[str] = []

    def emit(self, record: logging.LogRecord) -> None:
        self.messages.append(record.getMessage())


@pytest.fixture
def runtime_logs() -> Iterator[_RecordCollector]:
    """Attach a collector to the runtime logger for the duration of a test."""
    logger = logging.getLogger("para_dashboard.runtime")
    collector = _RecordCollector()
    logger.addHandler(collector)
    try:
        yield collector
    finally:
        logger.removeHandler(collector)


# --------------------------------------------------------------------------
# Stream shape: start line, result lines, end line.
# --------------------------------------------------------------------------


def test_stream_frames_start_results_and_end(monkeypatch: pytest.MonkeyPatch) -> None:
    """The list stream is a start line, one result line per selected
    Provider, and an end line — with exactly the contract's fields."""
    app = _app(monkeypatch, _record("alpha"), _record("beta"))
    with TestClient(app) as client:
        lines = _stream(client, "/api/v1/entities")

    (start,) = [line for line in lines if line["type"] == "start"]
    assert set(start) == {"type", "providers"}
    assert start["providers"] == [
        {"id": "alpha", "displayName": "Alpha", "sourceAppName": "PARA Sample"},
        {"id": "beta", "displayName": "Beta", "sourceAppName": "PARA Sample"},
    ]
    results = _results(lines)
    assert len(results) == 2
    for result in results:
        assert set(result) == {"type", "providerId", "status", "entities", "errors"}
        assert result["status"] == "success"
        assert result["errors"] == []
        for entity in result["entities"]:
            assert set(entity) == {"category", "entityRef", "name", "contentsUrl"}
    (end,) = [line for line in lines if line["type"] == "end"]
    assert end == {"type": "end", "status": "success"}


def test_start_line_keeps_configuration_order(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """The start line lists Providers in configuration order, whatever the
    result lines' completion order turns out to be."""
    app = _app(monkeypatch, _record("gamma"), _record("alpha"), _record("beta"))
    with TestClient(app) as client:
        lines = _stream(client, "/api/v1/entities")

    (start,) = [line for line in lines if line["type"] == "start"]
    assert [provider["id"] for provider in start["providers"]] == [
        "gamma",
        "alpha",
        "beta",
    ]


def test_result_lines_follow_completion_order(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Results stream as Providers complete, not in configuration order:
    the fast Provider's line precedes the timed-out slow one."""
    app = _app(
        monkeypatch,
        _record("slow", variant="slow"),
        _record("fast", variant="empty"),
        PARA_PROVIDER_TIMEOUT_SECONDS="0.05",
    )
    with TestClient(app) as client:
        lines = _stream(client, "/api/v1/entities")

    (start,) = [line for line in lines if line["type"] == "start"]
    assert [provider["id"] for provider in start["providers"]] == ["slow", "fast"]
    assert [result["providerId"] for result in _results(lines)] == ["fast", "slow"]
    assert _result(lines, "fast")["status"] == "success"
    assert _result(lines, "slow")["status"] == "failed"
    assert lines[-1] == {"type": "end", "status": "partial"}


# --------------------------------------------------------------------------
# End-status semantics.
# --------------------------------------------------------------------------


def test_end_success_when_every_provider_succeeds(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    app = _app(monkeypatch, _record("alpha"), _record("beta", variant="empty"))
    with TestClient(app) as client:
        lines = _stream(client, "/api/v1/entities")
    assert lines[-1] == {"type": "end", "status": "success"}


def test_end_partial_when_one_provider_fails(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    app = _app(monkeypatch, _record("alpha"), _record("ghost", plugin="absent"))
    with TestClient(app) as client:
        lines = _stream(client, "/api/v1/entities")

    assert _result(lines, "alpha")["status"] == "success"
    assert _result(lines, "ghost")["status"] == "failed"
    assert lines[-1] == {"type": "end", "status": "partial"}


def test_end_failed_when_every_provider_fails(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    app = _app(
        monkeypatch,
        _record("ghost", plugin="absent"),
        _record("broken", variant="broken"),
    )
    with TestClient(app) as client:
        lines = _stream(client, "/api/v1/entities")

    assert [result["status"] for result in _results(lines)] == ["failed", "failed"]
    assert lines[-1] == {"type": "end", "status": "failed"}


# --------------------------------------------------------------------------
# Unavailable Providers on the stream.
# --------------------------------------------------------------------------


def test_unavailable_provider_listed_without_source_app_name(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A Provider whose plugin cannot load is still listed on the start
    line — without ``sourceAppName``, which is unknown for it."""
    app = _app(monkeypatch, _record("ghost", plugin="absent"))
    with TestClient(app) as client:
        lines = _stream(client, "/api/v1/entities")

    (start,) = [line for line in lines if line["type"] == "start"]
    assert start["providers"] == [{"id": "ghost", "displayName": "Ghost"}]
    result = _result(lines, "ghost")
    assert result["status"] == "failed"
    assert result["entities"] == []
    (error,) = result["errors"]
    assert set(error) == {"code", "message"}  # whole-read error: no entity scope
    assert error["code"] == "provider_unavailable"
    assert error["message"]
    assert lines[-1] == {"type": "end", "status": "failed"}


def test_broken_activation_is_isolated_from_healthy_providers(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A failing factory takes down only its own Provider; the healthy one
    still streams its enumeration."""
    app = _app(
        monkeypatch,
        _record("broken", variant="broken"),
        _record("alpha"),
    )
    with TestClient(app) as client:
        lines = _stream(client, "/api/v1/entities")

    assert _result(lines, "broken")["status"] == "failed"
    assert _result(lines, "alpha")["status"] == "success"
    assert _result(lines, "alpha")["entities"]
    assert lines[-1] == {"type": "end", "status": "partial"}


def test_activation_failure_never_leaks_settings_or_credentials(
    monkeypatch: pytest.MonkeyPatch,
    runtime_logs: Iterator[_RecordCollector],
) -> None:
    """The sample's broken factory embeds its settings and credentials in its
    exception; neither may reach the client — nor the logs (AC1 safe
    credentials; docs/provider-interface.md: the dashboard "does not expose
    exception text, settings, or credentials")."""
    app = _app(
        monkeypatch,
        _record(
            "broken",
            variant="broken",
            settings={"variant": "broken", "api_key": "key-abc123"},
            credentials={"token": "sup3r-secret"},
        ),
    )
    with TestClient(app) as client:
        response = client.get("/api/v1/entities")

    assert response.status_code == 200
    assert "sup3r-secret" not in response.text
    assert "key-abc123" not in response.text
    assert not any(
        "sup3r-secret" in message or "key-abc123" in message
        for message in runtime_logs.messages
    )
    # The log stays diagnostically useful: the Provider ID and the failure
    # class, never the exception text.
    assert any(
        "broken" in message and "RuntimeError" in message
        for message in runtime_logs.messages
    )
    lines = ndjson_lines(response.text)
    assert _result(lines, "broken")["errors"][0]["code"] == "provider_unavailable"


# --------------------------------------------------------------------------
# Timeouts.
# --------------------------------------------------------------------------


def test_timeout_is_a_failure_not_absence(monkeypatch: pytest.MonkeyPatch) -> None:
    app = _app(
        monkeypatch,
        _record("slow", variant="slow"),
        PARA_PROVIDER_TIMEOUT_SECONDS="0.05",
    )
    with TestClient(app) as client:
        lines = _stream(client, "/api/v1/entities")

    result = _result(lines, "slow")
    assert result["status"] == "failed"
    assert result["entities"] == []
    (error,) = result["errors"]
    assert error["code"] == "provider_timeout"
    assert "entity" not in error
    assert lines[-1] == {"type": "end", "status": "failed"}


# --------------------------------------------------------------------------
# Validation outcomes on the stream.
# --------------------------------------------------------------------------


def test_colliding_reports_are_rejected_with_a_scoped_error(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Both colliding reports are rejected (wayfinder #4) while the other
    reports survive; the error names the colliding logical address."""
    app = _app(monkeypatch, _record("collider", variant="collide"))
    with TestClient(app) as client:
        lines = _stream(client, "/api/v1/entities")

    result = _result(lines, "collider")
    assert result["status"] == "partial"
    assert [(entity["category"], entity["entityRef"]) for entity in result["entities"]] == [
        ("projects", "solo"),
        ("resources", "twin"),
    ]
    (error,) = result["errors"]
    assert error["code"] == "provider_contract_error"
    assert error["entity"] == {"category": "projects", "entityRef": "twin"}
    assert lines[-1] == {"type": "end", "status": "partial"}


def test_a_colliding_provider_does_not_hide_another_providers_match(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A same-Provider collision rejects both of the colliding Provider's
    reports while another Provider's clean match on the same normalized key
    survives (#17: "retaining unrelated reports and matching contributions
    from other Providers")."""
    app = _app(
        monkeypatch,
        _record("collider", variant="collide"),
        _record("mate", variant="collide-mate"),
    )
    with TestClient(app) as client:
        lines = _stream(client, "/api/v1/entities")

    collider = _result(lines, "collider")
    assert collider["status"] == "partial"
    assert [
        (entity["category"], entity["entityRef"]) for entity in collider["entities"]
    ] == [("projects", "solo"), ("resources", "twin")]
    mate = _result(lines, "mate")
    assert mate["status"] == "success"
    assert [
        (entity["category"], entity["entityRef"]) for entity in mate["entities"]
    ] == [("projects", "twin")]
    assert lines[-1] == {"type": "end", "status": "partial"}


@pytest.mark.parametrize("variant", ["blank-name", "bad-category"])
def test_unrepresentable_results_fail_the_whole_read(
    monkeypatch: pytest.MonkeyPatch, variant: str
) -> None:
    """A result the dashboard cannot represent fails the whole read: no
    entities, and the error cannot be scoped to one entity."""
    app = _app(monkeypatch, _record("bad", variant=variant))
    with TestClient(app) as client:
        lines = _stream(client, "/api/v1/entities")

    result = _result(lines, "bad")
    assert result["status"] == "failed"
    assert result["entities"] == []
    (error,) = result["errors"]
    assert error["code"] == "provider_contract_error"
    assert "entity" not in error
    assert lines[-1] == {"type": "end", "status": "failed"}


def test_scoped_issue_keeps_the_entity_and_reports_safely(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    app = _app(monkeypatch, _record("issuer", variant="issue"))
    with TestClient(app) as client:
        lines = _stream(client, "/api/v1/entities")

    result = _result(lines, "issuer")
    assert result["status"] == "partial"
    assert [entity["name"] for entity in result["entities"]] == ["Wellness", "Budget"]
    (error,) = result["errors"]
    assert error["code"] == "provider_read_failed"
    assert error["entity"] == {"category": "areas", "entityRef": "wellness"}
    assert lines[-1] == {"type": "end", "status": "partial"}


def test_empty_enumeration_is_a_successful_read(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    app = _app(monkeypatch, _record("empty", variant="empty"))
    with TestClient(app) as client:
        lines = _stream(client, "/api/v1/entities")

    result = _result(lines, "empty")
    assert result["status"] == "success"
    assert result["entities"] == []
    assert result["errors"] == []
    assert lines[-1] == {"type": "end", "status": "success"}


# --------------------------------------------------------------------------
# Entity wire shape: normalized identity, original spelling, links.
# --------------------------------------------------------------------------


def test_entity_ref_encodes_the_normalized_name(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """``entityRef`` is the canonical encoding of the *normalized* name; the
    ``name`` field keeps the contributing Provider's original spelling."""
    app = _app(monkeypatch, _record("alpha"))
    with TestClient(app) as client:
        lines = _stream(client, "/api/v1/entities")

    entities = _result(lines, "alpha")["entities"]
    by_normalized = {decode_segment(entity["entityRef"]): entity for entity in entities}
    # "Gym Membership" normalizes to "gym membership", which needs encoding.
    gym = by_normalized["gym membership"]
    assert gym["name"] == "Gym Membership"
    assert gym["entityRef"] == encode_segment("gym membership")
    assert decode_segment(gym["entityRef"]) == "gym membership"
    assert gym["contentsUrl"] == f"/api/v1/areas/{gym['entityRef']}"
    # A safe normalized name stays as-is in the reference.
    travel = by_normalized["travel"]
    assert travel["name"] == "Travel"
    assert travel["entityRef"] == "travel"
    assert travel["contentsUrl"] == "/api/v1/projects/travel"
    assert re.match(r"^/api/v1/", travel["contentsUrl"])


def test_merge_key_is_category_plus_entity_ref(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Two Providers reporting the same normalized name produce the same
    ``(category, entityRef)`` key (the client merges on it), while the same
    name in another category is a different group."""
    app = _app(monkeypatch, _record("alpha"), _record("beta", variant="beta"))
    with TestClient(app) as client:
        lines = _stream(client, "/api/v1/entities")

    alpha_travel = next(
        entity
        for entity in _result(lines, "alpha")["entities"]
        if entity["category"] == "projects"
    )
    beta_travel = next(
        entity
        for entity in _result(lines, "beta")["entities"]
        if entity["category"] == "projects" and entity["entityRef"] == "travel"
    )
    assert alpha_travel["entityRef"] == beta_travel["entityRef"] == "travel"
    # The spellings differ; the merge display name comes from the lowest
    # Provider ID client-side (alpha < beta), which is a frontend concern.
    assert alpha_travel["name"] == "Travel"
    assert beta_travel["name"] == "travel"


# --------------------------------------------------------------------------
# The providerId filter.
# --------------------------------------------------------------------------


def test_filter_selects_exactly_one_provider(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    app = _app(monkeypatch, _record("alpha"), _record("beta"))
    with TestClient(app) as client:
        lines = _stream(client, "/api/v1/entities?providerId=beta")

    (start,) = [line for line in lines if line["type"] == "start"]
    assert [provider["id"] for provider in start["providers"]] == ["beta"]
    assert [result["providerId"] for result in _results(lines)] == ["beta"]
    assert lines[-1] == {"type": "end", "status": "success"}


def test_filter_takes_the_original_unencoded_id(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """The query filter compares the original Provider ID (URL-escaped in
    the query, never the canonical segment encoding)."""
    app = _app(monkeypatch, _record("My Source"))
    with TestClient(app) as client:
        lines = _stream(client, "/api/v1/entities?providerId=My%20Source")

    (start,) = [line for line in lines if line["type"] == "start"]
    assert start["providers"][0]["id"] == "My Source"
    assert lines[-1] == {"type": "end", "status": "success"}


def test_filter_unknown_provider_is_not_found(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    app = _app(monkeypatch, _record("alpha"))
    with TestClient(app) as client:
        problem = _problem(client, "/api/v1/entities?providerId=nope")

    assert problem["status"] == 404
    assert problem["code"] == "provider_not_found"


@pytest.mark.parametrize("query", ["providerId=", "providerId=alpha&providerId=beta"])
def test_filter_invalid_values_are_invalid_request(
    monkeypatch: pytest.MonkeyPatch, query: str
) -> None:
    """Filter validation precedes Provider lookup, with Providers configured
    or not."""
    app = _app(monkeypatch, _record("alpha"))
    with TestClient(app) as client:
        problem = _problem(client, f"/api/v1/entities?{query}")

    assert problem["status"] == 400
    assert problem["code"] == "invalid_request"


def test_filter_on_unavailable_provider_streams_its_failure(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """An unavailable Provider is still configured: filtering to it streams
    its failure rather than a 404."""
    app = _app(monkeypatch, _record("ghost", plugin="absent"))
    with TestClient(app) as client:
        lines = _stream(client, "/api/v1/entities?providerId=ghost")

    (start,) = [line for line in lines if line["type"] == "start"]
    assert start["providers"] == [{"id": "ghost", "displayName": "Ghost"}]
    assert _result(lines, "ghost")["errors"][0]["code"] == "provider_unavailable"
    assert lines[-1] == {"type": "end", "status": "failed"}


# --------------------------------------------------------------------------
# Entity contents reads (issue #23).
# --------------------------------------------------------------------------


def test_contents_route_streams_each_providers_contribution(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """One result line per selected Provider in the documented contents
    shape: the start line precedes them, the end line follows."""
    app = _app(monkeypatch, _record("alpha"), _record("beta", variant="beta"))
    with TestClient(app) as client:
        lines = _stream(client, "/api/v1/projects/travel")

    (start,) = [line for line in lines if line["type"] == "start"]
    assert start["providers"] == [
        {"id": "alpha", "displayName": "Alpha", "sourceAppName": "PARA Sample"},
        {"id": "beta", "displayName": "Beta", "sourceAppName": "PARA Sample"},
    ]
    alpha = _result(lines, "alpha")
    assert set(alpha) == {
        "type",
        "providerId",
        "status",
        "files",
        "notes",
        "taskLists",
        "errors",
    }
    assert alpha["status"] == "success"
    assert alpha["errors"] == []
    assert alpha["files"] == [
        {
            "title": "Travel Checklist",
            "relativePath": "Files/Checklist.pdf",
            "sourceUrl": "sample://files/checklist",
            "createdAt": "2024-01-15T09:30:00+00:00",
            "lastModifiedAt": "2024-02-20T16:45:00+00:00",
            "sizeBytes": 687,
            "mimeType": "application/pdf",
            "downloadUrl": "/api/v1/projects/travel/files/alpha/Files/Checklist.pdf",
        }
    ]
    assert alpha["notes"] == [
        {
            "title": "Travel Index",
            "relativePath": "Notes/Index.md",
            "sourceUrl": "sample://notes/index",
            "bodyUrl": "/api/v1/projects/travel/notes/alpha/Notes/Index.md",
        },
        {
            "title": "Travel Empty",
            "relativePath": "Notes/Empty.md",
            "sourceUrl": "sample://notes/empty",
            "bodyUrl": "/api/v1/projects/travel/notes/alpha/Notes/Empty.md",
        },
    ]
    assert alpha["taskLists"] == [
        {
            "name": "Travel Tasks",
            "tasks": [
                {
                    "title": "First step",
                    "relativePath": "Tasks/first-step.md",
                    "status": "open",
                    "dueDate": "2024-03-01",
                    "children": [
                        {
                            "title": "Nested detail",
                            "relativePath": "Tasks/nested-detail.md",
                            "status": "completed",
                            "children": [],
                        }
                    ],
                },
                {
                    "title": "Second step",
                    "relativePath": "Tasks/second-step.md",
                    "status": "completed",
                    "children": [],
                },
            ],
        }
    ]
    # The second Provider contributes under its own original spelling.
    beta = _result(lines, "beta")
    assert beta["status"] == "success"
    assert beta["files"][0]["title"] == "travel Checklist"
    assert (
        beta["files"][0]["downloadUrl"]
        == "/api/v1/projects/travel/files/beta/Files/Checklist.pdf"
    )
    assert lines[-1] == {"type": "end", "status": "success"}


def test_contents_route_marks_providers_that_do_not_know_the_entity_absent(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A Provider that did not list the entity still reads it: its absence
    is confirmed with empty data, and another Provider's presence makes the
    whole read succeed. The request follows the canonical ``entityRef`` the
    list stream emits — the encoding of the normalized name."""
    entity_ref = encode_segment(normalize_entity_name("Website Redesign"))
    app = _app(monkeypatch, _record("alpha"), _record("beta", variant="beta"))
    with TestClient(app) as client:
        lines = _stream(client, f"/api/v1/projects/{entity_ref}")

    alpha = _result(lines, "alpha")
    assert alpha["status"] == "success"
    assert alpha["files"][0]["downloadUrl"].startswith(
        f"/api/v1/projects/{entity_ref}/files/alpha/"
    )
    assert _result(lines, "beta") == {
        "type": "provider",
        "providerId": "beta",
        "status": "absent",
        "files": [],
        "notes": [],
        "taskLists": [],
        "errors": [],
    }
    assert lines[-1] == {"type": "end", "status": "success"}


def test_contents_end_partial_when_one_provider_fails(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A failed contribution alongside a successful one: the read keeps the
    usable portion and ends ``partial``."""
    app = _app(monkeypatch, _record("alpha"), _record("failing", variant="item-fail"))
    with TestClient(app) as client:
        lines = _stream(client, "/api/v1/projects/travel")

    assert _result(lines, "alpha")["status"] == "success"
    failing = _result(lines, "failing")
    assert failing["status"] == "failed"
    assert failing["files"] == []
    assert failing["notes"] == []
    assert failing["taskLists"] == []
    assert failing["errors"][0]["code"] == "provider_read_failed"
    assert failing["errors"][0]["message"]
    assert lines[-1] == {"type": "end", "status": "partial"}


def test_contents_end_partial_when_failures_mix_with_absence(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Any Provider error means ``partial``, including when every other
    Provider confirmed absence."""
    app = _app(
        monkeypatch,
        _record("failing", variant="item-fail"),
        _record("quiet", variant="item-absent"),
    )
    with TestClient(app) as client:
        lines = _stream(client, "/api/v1/projects/travel")

    assert _result(lines, "failing")["status"] == "failed"
    assert _result(lines, "quiet")["status"] == "absent"
    assert lines[-1] == {"type": "end", "status": "partial"}


def test_contents_end_failed_when_every_provider_fails(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    app = _app(
        monkeypatch,
        _record("failing", variant="item-fail"),
        _record("ghost", plugin="absent"),
    )
    with TestClient(app) as client:
        lines = _stream(client, "/api/v1/projects/travel")

    assert [result["status"] for result in _results(lines)] == ["failed", "failed"]
    assert lines[-1] == {"type": "end", "status": "failed"}


def test_contents_end_absent_when_every_provider_confirms_absence(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    app = _app(
        monkeypatch,
        _record("one", variant="item-absent"),
        _record("two", variant="item-absent"),
    )
    with TestClient(app) as client:
        lines = _stream(client, "/api/v1/projects/travel")

    assert [result["status"] for result in _results(lines)] == ["absent", "absent"]
    assert lines[-1] == {"type": "end", "status": "absent"}


def test_contents_keeps_the_usable_portion_with_a_scoped_error(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """An unrepresentable file is dropped with a section-scoped contract
    error while the usable file survives."""
    app = _app(monkeypatch, _record("alpha", variant="item-contract"))
    with TestClient(app) as client:
        lines = _stream(client, "/api/v1/projects/travel")

    result = _result(lines, "alpha")
    assert result["status"] == "partial"
    assert len(result["files"]) == 1
    assert result["files"][0]["title"] == "Sample Checklist"
    assert result["notes"] == []
    assert result["taskLists"] == []
    (error,) = result["errors"]
    assert error["code"] == "provider_contract_error"
    assert error["message"]
    assert error["section"] == "files"
    assert lines[-1] == {"type": "end", "status": "partial"}


def test_contents_timeout_reports_provider_timeout(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    app = _app(
        monkeypatch,
        _record("slow", variant="item-slow"),
        PARA_PROVIDER_TIMEOUT_SECONDS="0.05",
    )
    with TestClient(app) as client:
        lines = _stream(client, "/api/v1/projects/travel")

    result = _result(lines, "slow")
    assert result["status"] == "failed"
    assert result["errors"][0]["code"] == "provider_timeout"
    assert lines[-1] == {"type": "end", "status": "failed"}


def test_contents_unavailable_provider_streams_its_failure(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A Provider whose plugin cannot load is still selected: its contents
    read streams the documented failure."""
    app = _app(monkeypatch, _record("ghost", plugin="absent"))
    with TestClient(app) as client:
        lines = _stream(client, "/api/v1/projects/travel")

    (start,) = [line for line in lines if line["type"] == "start"]
    assert start["providers"] == [{"id": "ghost", "displayName": "Ghost"}]
    result = _result(lines, "ghost")
    assert result["status"] == "failed"
    assert result["errors"][0]["code"] == "provider_unavailable"
    assert lines[-1] == {"type": "end", "status": "failed"}


def test_contents_result_lines_follow_completion_order(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Results stream as Providers complete, not in configuration order:
    the fast Provider's line precedes the timed-out slow one."""
    app = _app(
        monkeypatch,
        _record("slow", variant="slow"),
        _record("fast", variant="empty"),
        PARA_PROVIDER_TIMEOUT_SECONDS="0.05",
    )
    with TestClient(app) as client:
        lines = _stream(client, "/api/v1/projects/travel")

    (start,) = [line for line in lines if line["type"] == "start"]
    assert [provider["id"] for provider in start["providers"]] == ["slow", "fast"]
    assert [result["providerId"] for result in _results(lines)] == ["fast", "slow"]
    assert _result(lines, "fast")["status"] == "absent"
    assert _result(lines, "slow")["errors"][0]["code"] == "provider_timeout"
    assert lines[-1] == {"type": "end", "status": "partial"}


def test_contents_filter_selects_one_provider(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """The filter restricts the read to one Provider; the other
    contributions stay invisible."""
    app = _app(monkeypatch, _record("alpha"), _record("beta", variant="beta"))
    with TestClient(app) as client:
        lines = _stream(client, "/api/v1/projects/travel?providerId=beta")

    (start,) = [line for line in lines if line["type"] == "start"]
    assert [provider["id"] for provider in start["providers"]] == ["beta"]
    assert len(_results(lines)) == 1
    beta = _result(lines, "beta")
    assert beta["status"] == "success"
    # The visible contribution is the filtered Provider's own.
    assert beta["files"][0]["title"] == "travel Checklist"
    assert lines[-1] == {"type": "end", "status": "success"}


def test_contents_filter_unknown_provider_is_not_found(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    app = _app(monkeypatch, _record("alpha"))
    with TestClient(app) as client:
        problem = _problem(client, "/api/v1/projects/travel?providerId=nope")

    assert problem["status"] == 404
    assert problem["code"] == "provider_not_found"


# --------------------------------------------------------------------------
# File downloads and note bodies (issue #23).
# --------------------------------------------------------------------------


def test_download_streams_the_file_as_an_attachment(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """The file bytes stream as an attachment with the Provider's media
    type, a safely quoted filename, and the known size."""
    app = _app(monkeypatch, _record("alpha"))
    with TestClient(app) as client:
        response = client.get(
            "/api/v1/projects/travel/files/alpha/Files/Checklist.pdf"
        )

    assert response.status_code == 200
    assert response.headers["cache-control"] == "no-store"
    assert response.headers["content-type"].startswith("application/pdf")
    assert (
        response.headers["content-disposition"]
        == 'attachment; filename="sample-checklist.pdf"'
    )
    body = response.content
    assert response.headers["content-length"] == str(len(body))
    # The sample file is a minimal but genuinely valid PDF — it opens in
    # any viewer — not placeholder text.
    assert body.startswith(b"%PDF-1.")
    assert body.endswith(b"%%EOF\n")


def test_download_without_a_known_size_omits_content_length(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A download whose exact size the Provider did not report carries no
    ``Content-Length`` and defaults to the octet-stream media type."""
    app = _app(monkeypatch, _record("alpha"))
    with TestClient(app) as client:
        response = client.get("/api/v1/projects/travel/files/alpha/Files/Plain.bin")

    assert response.status_code == 200
    assert response.headers["content-type"].startswith("application/octet-stream")
    assert "content-length" not in response.headers
    assert (
        response.headers["content-disposition"] == 'attachment; filename="plain-data.bin"'
    )
    assert response.content == b"plain sample bytes\n"


def test_download_encodes_non_ascii_filenames_safely(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A non-ASCII filename uses the UTF-8 extended form, with an
    ASCII-replaced fallback for clients that ignore it."""
    app = _app(monkeypatch, _record("alpha"))
    with TestClient(app) as client:
        response = client.get("/api/v1/projects/travel/files/alpha/Files/Dossier.bin")

    assert response.status_code == 200
    disposition = response.headers["content-disposition"]
    assert disposition.startswith("attachment; filename=")
    assert "filename*=UTF-8''dossier-caf%C3%A9.bin" in disposition
    assert response.content == b"dossier bytes\n"


def test_download_confirmed_absence_is_not_found(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """The owning Provider confirmed the file does not exist."""
    app = _app(monkeypatch, _record("alpha"))
    with TestClient(app) as client:
        problem = _problem(
            client, "/api/v1/projects/travel/files/alpha/Files/Missing.bin"
        )

    assert problem["status"] == 404
    assert problem["code"] == "file_not_found"
    assert problem["detail"]


def test_download_terminates_the_provider_context_after_completion(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """After the transfer completes the dashboard released the Provider's
    file context — exactly once."""
    app = _app(monkeypatch, _record("alpha"))
    with TestClient(app) as client:
        response = client.get(
            "/api/v1/projects/travel/files/alpha/Files/Checklist.pdf"
        )
        assert response.status_code == 200

        selection = app.state["provider_runtime"].select(None)
        (active,) = [
            provider for provider in selection if isinstance(provider, ActiveProvider)
        ]
        (context,) = active.instance.opened_files
        assert context.entered == 1
        assert context.exited == 1


def test_download_mid_stream_failure_aborts_the_transfer(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A Provider failure after the transfer started aborts it: the client
    sees the connection fail instead of a clean end — never a problem
    response, because the headers already went out — and the Provider's
    file context is terminated exactly once."""
    app = _app(monkeypatch, _record("aborter", variant="item-abort"))
    with TestClient(app) as client:
        with pytest.raises(LitestarException) as exc_info:
            client.get("/api/v1/projects/travel/files/aborter/Any/Path.bin")

        # The Provider's own failure is chained beneath the framework's
        # after-response-started wrapper.
        group = exc_info.value.__cause__
        assert isinstance(group, ExceptionGroup)
        assert any(isinstance(exc, OSError) for exc in group.exceptions)

        selection = app.state["provider_runtime"].select(None)
        (active,) = [
            provider for provider in selection if isinstance(provider, ActiveProvider)
        ]
        (context,) = active.instance.opened_files
        assert context.entered == 1
        assert context.exited == 1


@pytest.mark.parametrize(
    ("record", "env", "status", "code"),
    [
        (
            _record("alpha", variant="item-fail"),
            {},
            502,
            "provider_read_failed",
        ),
        (
            _record("alpha", variant="item-contract"),
            {},
            502,
            "provider_contract_error",
        ),
        (
            _record("alpha", variant="item-slow"),
            {"PARA_PROVIDER_TIMEOUT_SECONDS": "0.05"},
            504,
            "provider_timeout",
        ),
        (
            _record("ghost", plugin="absent"),
            {},
            503,
            "provider_unavailable",
        ),
    ],
    ids=["read-failed", "contract-error", "timeout", "unavailable"],
)
def test_item_reads_map_provider_failures_to_documented_statuses(
    monkeypatch: pytest.MonkeyPatch,
    record: dict[str, Any],
    env: dict[str, str],
    status: int,
    code: str,
) -> None:
    """Both item routes map every Provider failure code to its documented
    status: 502 for a failed read or contract violation, 503 for an
    unavailable Provider, 504 for a timeout."""
    app = _app(monkeypatch, record, **env)
    segment = encode_segment(record["id"])
    with TestClient(app) as client:
        file_problem = _problem(
            client, f"/api/v1/projects/travel/files/{segment}/Any/Path.bin"
        )
        note_problem = _problem(
            client, f"/api/v1/projects/travel/notes/{segment}/Any/Path.md"
        )

    for problem in (file_problem, note_problem):
        assert problem["status"] == status
        assert problem["code"] == code
        assert problem["detail"]


def test_item_routes_accept_encoded_provider_ids(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """The path segment is the canonical encoding of the Provider ID; the
    read resolves it and serves that Provider's answer."""
    app = _app(monkeypatch, _record("My Source"))
    segment = encode_segment("My Source")
    with TestClient(app) as client:
        response = client.get(f"/api/v1/projects/travel/files/{segment}/Any/Path.bin")

    # "My Source" serves the alpha dataset: it knows Travel, but not this path.
    assert response.status_code == 404
    assert response.json()["code"] == "file_not_found"


def test_item_routes_unknown_provider_is_not_found(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    app = _app(monkeypatch, _record("alpha"))
    with TestClient(app) as client:
        problem = _problem(
            client, "/api/v1/projects/travel/files/nope/a.pdf"
        )

    assert problem["status"] == 404
    assert problem["code"] == "provider_not_found"


def test_note_body_route_returns_the_markdown(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    app = _app(monkeypatch, _record("alpha"))
    with TestClient(app) as client:
        response = client.get("/api/v1/projects/travel/notes/alpha/Notes/Index.md")

    assert response.status_code == 200
    assert response.headers["cache-control"] == "no-store"
    assert response.headers["content-type"].startswith("application/json")
    assert response.json() == {
        "markdown": "# Travel\n\nDeterministic sample body for Notes/Index.md.\n"
    }


def test_note_body_empty_string_is_a_valid_body(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """The empty string is a valid empty note, distinct from absence."""
    app = _app(monkeypatch, _record("alpha"))
    with TestClient(app) as client:
        response = client.get("/api/v1/projects/travel/notes/alpha/Notes/Empty.md")

    assert response.status_code == 200
    assert response.json() == {"markdown": ""}


def test_note_confirmed_absence_is_not_found(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """The owning Provider confirmed the note does not exist."""
    app = _app(monkeypatch, _record("alpha"))
    with TestClient(app) as client:
        problem = _problem(
            client, "/api/v1/projects/travel/notes/alpha/Notes/Missing.md"
        )

    assert problem["status"] == 404
    assert problem["code"] == "note_not_found"
    assert problem["detail"]


# --------------------------------------------------------------------------
# Deployment configuration at the app boundary.
# --------------------------------------------------------------------------


@pytest.mark.parametrize(
    "raw",
    [
        "not json",
        "{}",
        '[{"id": "alpha", "displayName": "Alpha"}]',  # missing plugin
        '[{"id": "alpha", "displayName": "A", "plugin": "sample"},'
        ' {"id": "alpha", "displayName": "B", "plugin": "sample"}]',  # duplicate
    ],
)
def test_invalid_provider_configuration_fails_startup(
    monkeypatch: pytest.MonkeyPatch, raw: str
) -> None:
    monkeypatch.setenv("PARA_PROVIDERS", raw)
    with pytest.raises(ProviderConfigError):
        create_app()


def test_invalid_timeout_fails_startup(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("PARA_PROVIDERS", "[]")
    monkeypatch.setenv("PARA_PROVIDER_TIMEOUT_SECONDS", "abc")
    with pytest.raises(ProviderConfigError):
        create_app()


def test_unset_configuration_still_builds_the_app(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """The conftest fixture removed the variables: zero-Provider default."""
    app = create_app()
    with TestClient(app) as client:
        lines = _stream(client, "/api/v1/entities")
    assert lines == [
        {"type": "start", "providers": []},
        {"type": "end", "status": "success"},
    ]


# --------------------------------------------------------------------------
# App lifecycle: shutdown closes the active instances.
# --------------------------------------------------------------------------

def test_app_shutdown_closes_active_provider_instances(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """create_app wires the runtime into the app lifecycle (AC1): every
    active instance is open while the app serves and closed when it shuts
    down, at the app boundary rather than the runtime's own seam."""
    app = _app(monkeypatch, _record("alpha"))
    with TestClient(app) as client:
        lines = _stream(client, "/api/v1/entities")
        assert lines[-1] == {"type": "end", "status": "success"}
        selection = app.state["provider_runtime"].select(None)
        (active,) = [
            provider
            for provider in selection
            if isinstance(provider, ActiveProvider)
        ]
        assert active.record.id == "alpha"
        assert active.instance.closed is False

    assert active.instance.closed is True
