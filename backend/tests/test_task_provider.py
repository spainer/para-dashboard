"""Tests for the Task provider plugin (issue #26, ``providers/task``).

Like the File and Markdown provider tests, these drive ``create_app()``
through real HTTP with the real Task plugin installed through its entry
point, so deployment configuration, plugin loading, and the plugin's
deterministic mapping behavior are exercised together. The plugin is never
imported by the tests — it is reached through the ``task`` entry point
exactly as a deployment loads it.

The fixture pins the issue #26 acceptance criteria against a simulated
non-PARA Source App export: the plugin explicitly maps the source list onto
``Projects/travel``, omits unmapped items everywhere (subtrees included),
reports synthetic exact task paths and optional metadata, and serves named
ordered task lists with nested subtasks, independent statuses, calendar due
dates, a deterministically overdue open task, and optional Source App links
— without production credentials.
"""

from __future__ import annotations

import json
from typing import Any

import pytest
from litestar import Litestar
from litestar.testing import TestClient

from ndjson import ndjson_lines
from para_dashboard.api.references import encode_relative_path
from para_dashboard.app import create_app

# --------------------------------------------------------------------------
# Helpers.
# --------------------------------------------------------------------------


def _record(**extra: Any) -> dict[str, Any]:
    """One deployment record for the Task plugin. The record carries no
    settings or credentials: the plugin serves fixed data and needs neither."""
    record: dict[str, Any] = {
        "id": "tasks",
        "displayName": "Tasks",
        "plugin": "task",
    }
    record.update(extra)
    return record


def _app(monkeypatch: pytest.MonkeyPatch, *records: dict[str, Any]) -> Litestar:
    """Build the app with the given deployment configuration."""
    if records:
        monkeypatch.setenv("PARA_PROVIDERS", json.dumps(list(records)))
    return create_app()


def _stream(client: TestClient, url: str) -> list[dict[str, Any]]:
    """GET url and return the parsed NDJSON stream (200, no-store, LF lines)."""
    response = client.get(url)
    assert response.status_code == 200
    assert response.headers["cache-control"] == "no-store"
    assert response.headers["content-type"].startswith("application/x-ndjson")
    return ndjson_lines(response.text)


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


def _walk_tasks(tasks: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Every task in the tree, parents before children, in wire order."""
    walked: list[dict[str, Any]] = []
    for task in tasks:
        walked.append(task)
        walked.extend(_walk_tasks(task["children"]))
    return walked


# --------------------------------------------------------------------------
# The deterministic fixture the plugin serves, as the tests expect it on the
# wire. The source export interleaves mapped and unmapped items; the mapped
# ones land in two named lists whose order follows first appearance, and each
# list keeps the source order of its items.
# --------------------------------------------------------------------------

_EXPECTED_TASK_LISTS: list[dict[str, Any]] = [
    {
        "name": "Trip Planning",
        "tasks": [
            {
                "title": "Book flights",
                "relativePath": "Tasks/trip-planning/book-flights.md",
                "sourceUrl": "https://tasks.example.com/travel/book-flights",
                "createdAt": "2024-01-10T09:00:00+00:00",
                "lastModifiedAt": "2024-02-01T14:30:00+00:00",
                "status": "open",
                "dueDate": "2024-03-01",
                "children": [
                    {
                        # The status is the Provider's own, independent of the
                        # parent's: an open parent with a completed child.
                        "title": "Choose airline",
                        "relativePath": (
                            "Tasks/trip-planning/book-flights/choose-airline.md"
                        ),
                        "status": "completed",
                        "children": [],
                    },
                    {
                        "title": "Reserve seat",
                        "relativePath": (
                            "Tasks/trip-planning/book-flights/reserve-seat.md"
                        ),
                        "status": "open",
                        "children": [],
                    },
                ],
            },
            {
                "title": "Reserve hotel",
                "relativePath": "Tasks/trip-planning/reserve-hotel.md",
                "createdAt": "2024-01-12T10:00:00+00:00",
                "status": "open",
                "dueDate": "2024-02-15",
                "children": [
                    {
                        "title": "Confirm late check-in",
                        "relativePath": (
                            "Tasks/trip-planning/reserve-hotel/confirm-late-check-in.md"
                        ),
                        "status": "completed",
                        "children": [],
                    },
                ],
            },
            {
                # No due date and no Source App link: the optional metadata
                # appears only when the Provider reported it.
                "title": "Plan airport transfer",
                "relativePath": "Tasks/trip-planning/plan-airport-transfer.md",
                "sourceUrl": "https://tasks.example.com/travel/airport-transfer",
                "status": "open",
                "children": [],
            },
        ],
    },
    {
        "name": "Packing",
        "tasks": [
            {
                # A completed parent with an open child: independence runs
                # both directions, and a past due date on a completed task
                # is not overdue.
                "title": "Pack travel gear",
                "relativePath": "Tasks/packing/pack-travel-gear.md",
                "status": "completed",
                "dueDate": "2024-02-20",
                "children": [
                    {
                        "title": "Pack rain jacket",
                        "relativePath": "Tasks/packing/pack-travel-gear/pack-rain-jacket.md",
                        "status": "open",
                        "children": [],
                    },
                ],
            },
        ],
    },
]


# --------------------------------------------------------------------------
# Discovery: the entity list over the entry-point-loaded plugin.
# --------------------------------------------------------------------------


def test_lists_the_explicitly_mapped_entity_only(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """The enumeration reports exactly the PARA destinations the export maps
    to — the unmapped source items create no entities."""
    app = _app(monkeypatch, _record())
    with TestClient(app) as client:
        lines = _stream(client, "/api/v1/entities")

    (start,) = [line for line in lines if line["type"] == "start"]
    assert start["providers"] == [
        {"id": "tasks", "displayName": "Tasks", "sourceAppName": "Trip Planner"}
    ]
    result = _result(lines, "tasks")
    assert result["status"] == "success"
    assert result["entities"] == [
        {
            "category": "projects",
            "entityRef": "travel",
            "name": "travel",
            "contentsUrl": "/api/v1/projects/travel",
        }
    ]
    assert result["errors"] == []
    assert lines[-1] == {"type": "end", "status": "success"}


# --------------------------------------------------------------------------
# Contents: the mapped task lists through the normal contents route.
# --------------------------------------------------------------------------


def test_contents_maps_the_source_list_onto_projects_travel(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """``read_entity`` resolves the mapped key without a prior listing and
    reports the named task lists in Provider order: nested subtasks in source
    order, independent statuses, calendar due dates, and the optional
    metadata exactly where the Provider reported it. Unsupported kinds stay
    empty."""
    app = _app(monkeypatch, _record())
    with TestClient(app) as client:
        lines = _stream(client, "/api/v1/projects/travel")

    result = _result(lines, "tasks")
    assert result["status"] == "success"
    assert result["files"] == []
    assert result["notes"] == []
    assert result["taskLists"] == _EXPECTED_TASK_LISTS
    assert result["errors"] == []
    assert lines[-1] == {"type": "end", "status": "success"}


def test_unmapped_source_items_are_omitted_everywhere(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """An export item without an explicit PARA mapping is omitted from the
    enumeration and from every contents read — its subtasks included, even a
    subtask that carries its own mapping (the unmapped item's whole subtree
    goes with it)."""
    app = _app(monkeypatch, _record())
    with TestClient(app) as client:
        entity_lines = _stream(client, "/api/v1/entities")
        contents_lines = _stream(client, "/api/v1/projects/travel")

    entity_result = _result(entity_lines, "tasks")
    assert entity_result["entities"] == [
        {
            "category": "projects",
            "entityRef": "travel",
            "name": "travel",
            "contentsUrl": "/api/v1/projects/travel",
        }
    ], "no entity for an unmapped item"

    result = _result(contents_lines, "tasks")
    tasks = _walk_tasks(
        [task for task_list in result["taskLists"] for task in task_list["tasks"]]
    )
    titles = {task["title"] for task in tasks}
    paths = {task["relativePath"] for task in tasks}
    assert "Book grocery delivery" not in titles
    assert "Check fridge" not in titles
    # "Order detergent" carries a mapping of its own, but its parent is
    # unmapped: the whole subtree is omitted.
    assert "Order detergent" not in titles
    assert not any(
        keyword in path.lower()
        for keyword in ("grocery", "fridge", "detergent")
        for path in paths
    )


def test_task_paths_are_synthetic_exact_and_unique(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Task paths are synthetic, slash-delimited, matched exactly and
    case-sensitively, and unique per Provider, entity, and kind — across
    lists and nested levels included."""
    app = _app(monkeypatch, _record())
    with TestClient(app) as client:
        lines = _stream(client, "/api/v1/projects/travel")

    result = _result(lines, "tasks")
    tasks = _walk_tasks(
        [task for task_list in result["taskLists"] for task in task_list["tasks"]]
    )
    paths = [task["relativePath"] for task in tasks]
    assert paths == [
        "Tasks/trip-planning/book-flights.md",
        "Tasks/trip-planning/book-flights/choose-airline.md",
        "Tasks/trip-planning/book-flights/reserve-seat.md",
        "Tasks/trip-planning/reserve-hotel.md",
        "Tasks/trip-planning/reserve-hotel/confirm-late-check-in.md",
        "Tasks/trip-planning/plan-airport-transfer.md",
        "Tasks/packing/pack-travel-gear.md",
        "Tasks/packing/pack-travel-gear/pack-rain-jacket.md",
    ], "the exact synthetic paths, in wire order"
    assert len(paths) == len(set(paths)), "paths are unique"
    for path in paths:
        segments = path.split("/")
        assert path == path.strip("/")
        assert all(segment not in ("", ".", "..") for segment in segments)


def test_due_dates_are_calendar_dates_and_overdue_task_is_open(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A due date is a calendar date on the wire (no time component), and
    the deterministically overdue task is an open task with a fixed past
    due date — overdue at any run time."""
    app = _app(monkeypatch, _record())
    with TestClient(app) as client:
        lines = _stream(client, "/api/v1/projects/travel")

    result = _result(lines, "tasks")
    tasks = _walk_tasks(
        [task for task_list in result["taskLists"] for task in task_list["tasks"]]
    )
    by_title = {task["title"]: task for task in tasks}

    for task in tasks:
        if "dueDate" in task:
            assert len(task["dueDate"]) == 10, "a calendar date, YYYY-MM-DD"
            assert task["dueDate"][4] == task["dueDate"][7] == "-"

    # The fixed 2024 due dates are past at any run time, so these open
    # tasks are deterministically overdue.
    assert by_title["Book flights"]["status"] == "open"
    assert by_title["Book flights"]["dueDate"] == "2024-03-01"
    assert by_title["Reserve hotel"]["status"] == "open"
    assert by_title["Reserve hotel"]["dueDate"] == "2024-02-15"
    # A past due date on a completed task is not an open overdue task.
    assert by_title["Pack travel gear"]["status"] == "completed"
    assert by_title["Pack travel gear"]["dueDate"] == "2024-02-20"


# --------------------------------------------------------------------------
# Absence and unsupported kinds.
# --------------------------------------------------------------------------


def test_unknown_entity_reports_confirmed_absence(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """An entity the export does not map to is confirmed absent — the
    contents read resolves keys on its own, without a prior listing."""
    app = _app(monkeypatch, _record())
    with TestClient(app) as client:
        lines = _stream(client, "/api/v1/projects/website-redesign")

    result = _result(lines, "tasks")
    assert result["status"] == "absent"
    assert result["files"] == []
    assert result["notes"] == []
    assert result["taskLists"] == []
    assert result["errors"] == []
    assert lines[-1] == {"type": "end", "status": "absent"}


def test_direct_reads_of_unsupported_kinds_report_absence(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """The plugin declares the ``tasks`` capability only: a direct note or
    file read reports the documented absence, even for a path the contents
    actually reported."""
    app = _app(monkeypatch, _record())
    with TestClient(app) as client:
        task_path = encode_relative_path("Tasks/trip-planning/book-flights.md")
        note = _problem(
            client,
            f"/api/v1/projects/travel/notes/tasks/{task_path}",
        )
        file = _problem(
            client,
            f"/api/v1/projects/travel/files/tasks/{task_path}",
        )

    assert note["code"] == "note_not_found"
    assert note["detail"] == "The owning Provider confirmed the note does not exist."
    assert file["code"] == "file_not_found"
    assert file["detail"] == "The owning Provider confirmed the file does not exist."


# --------------------------------------------------------------------------
# Activation: the plugin takes no configuration.
# --------------------------------------------------------------------------


@pytest.mark.parametrize(
    "configuration",
    [
        {"settings": {"unexpected": True}},
        {"credentials": {"token": "demo-token"}},
    ],
    ids=["settings", "credentials"],
)
def test_a_record_with_configuration_fails_activation_in_isolation(
    monkeypatch: pytest.MonkeyPatch, configuration: dict[str, object]
) -> None:
    """The plugin serves fixed data and its factory validates the record's
    configuration: a record carrying settings or credentials makes the
    Provider unavailable — isolated from any other Provider — instead of
    silently ignoring the configuration."""
    app = _app(
        monkeypatch,
        _record(**configuration),
        _record(id="other", displayName="Other"),
    )
    with TestClient(app) as client:
        lines = _stream(client, "/api/v1/entities")

    (start,) = [line for line in lines if line["type"] == "start"]
    # The failed Provider omits ``sourceAppName`` (unknown for it); the
    # second record activated normally and reports its Source App name.
    assert start["providers"] == [
        {"id": "tasks", "displayName": "Tasks"},
        {"id": "other", "displayName": "Other", "sourceAppName": "Trip Planner"},
    ]

    failed = _result(lines, "tasks")
    assert failed["status"] == "failed"
    assert failed["errors"][0]["code"] == "provider_unavailable"

    # The second record (no configuration) activates normally: the failure stays
    # scoped to the affected Provider.
    healthy = _result(lines, "other")
    assert healthy["status"] == "success"
    assert healthy["entities"] == [
        {
            "category": "projects",
            "entityRef": "travel",
            "name": "travel",
            "contentsUrl": "/api/v1/projects/travel",
        }
    ]
    assert lines[-1] == {"type": "end", "status": "partial"}
