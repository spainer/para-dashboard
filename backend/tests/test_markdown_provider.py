"""Tests for the bundled Markdown provider plugin (issue #25, ``providers/markdown``).

Like the File provider tests, these drive ``create_app()`` through real HTTP
with the real Markdown plugin installed through its entry point, so
deployment configuration, plugin loading, and the plugin's filesystem
behavior are exercised together against real folders (issue #15's layout
rules: the four category folders, entity subdirectories, case-insensitive
``.md`` files, unrendered UTF-8 source including empty notes, symlinks
ignored, no traversal). The plugin is never imported by the tests — it is
reached through the ``markdown`` entry point exactly as a deployment loads it.

The Python-boundary semantics (factory shape validation, traversal rejection,
absence vs failure on a note read, the unsupported file kind reporting
absence) are pinned on the activated runtime instance, and the scoped
permission failures run under an unprivileged process (the suite runs as
root here, where ``chmod 000`` alone would not block reads).
"""

from __future__ import annotations

import asyncio
import json
import os
import shutil
import subprocess
import sys
import tempfile
from collections.abc import Iterator
from datetime import datetime
from pathlib import Path
from typing import Any

import pytest
from litestar import Litestar
from litestar.testing import TestClient

from ndjson import ndjson_lines
from para_dashboard.api.references import encode_relative_path, encode_segment
from para_dashboard.app import create_app
from para_dashboard.provider import ProviderContractError, normalize_entity_name
from para_dashboard.runtime import (
    ActiveProvider,
    ProviderRuntime,
    parse_provider_records,
)

_CATEGORIES = ("Projects", "Areas", "Resources", "Archives")


# --------------------------------------------------------------------------
# Helpers.
# --------------------------------------------------------------------------


def _record(record_id: str, root: str | os.PathLike[str], **extra: Any) -> dict[str, Any]:
    """One deployment record for the Markdown plugin."""
    record: dict[str, Any] = {
        "id": record_id,
        "displayName": record_id.title(),
        "plugin": "markdown",
        "settings": {"root": str(root)},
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


def _write(path: Path, content: bytes = b"content\n") -> Path:
    """Write one file, creating parent directories."""
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(content)
    return path


def _entity(root: Path, category: str, name: str) -> Path:
    """One entity directory under its exact PARA category folder."""
    path = root / category / name
    path.mkdir(parents=True, exist_ok=True)
    return path


@pytest.fixture
def para_root(tmp_path: Path) -> Path:
    """A root with all four exact PARA category folders present."""
    root = tmp_path / "PARA"
    root.mkdir()
    for category in _CATEGORIES:
        (root / category).mkdir()
    return root


def _entity_pairs(result: dict[str, Any]) -> set[tuple[str, str]]:
    return {(entity["category"], entity["name"]) for entity in result["entities"]}


# --------------------------------------------------------------------------
# Discovery: the entity list stream over a real folder tree.
# --------------------------------------------------------------------------


def test_lists_entities_across_all_categories_including_empty_ones(
    monkeypatch: pytest.MonkeyPatch, para_root: Path
) -> None:
    """Every immediate child directory of the four exact PARA category folders is
    an entity — including entities with no notes — reported under the
    lowercase contract categories with the directory's own spelling."""
    _write(_entity(para_root, "Projects", "Travel") / "Notes" / "Index.md", b"# Travel\n")
    _entity(para_root, "Projects", "Website Redesign")  # empty entity
    _write(_entity(para_root, "Areas", "Health") / "plan.MD", b"# Health\n")
    _entity(para_root, "Areas", "Gym Membership")  # empty entity
    _entity(para_root, "Resources", "Recipe Index")  # empty entity
    _write(_entity(para_root, "Archives", "2024 Backups") / "old.md", b"# Old\n")
    app = _app(monkeypatch, _record("markdown", para_root))
    with TestClient(app) as client:
        lines = _stream(client, "/api/v1/entities")

    (start,) = [line for line in lines if line["type"] == "start"]
    assert start["providers"] == [
        {"id": "markdown", "displayName": "Markdown", "sourceAppName": "PARA Notes"}
    ]
    result = _result(lines, "markdown")
    assert result["status"] == "success"
    assert result["errors"] == []
    assert _entity_pairs(result) == {
        ("projects", "Travel"),
        ("projects", "Website Redesign"),
        ("areas", "Health"),
        ("areas", "Gym Membership"),
        ("resources", "Recipe Index"),
        ("archives", "2024 Backups"),
    }
    for entity in result["entities"]:
        assert set(entity) == {"category", "entityRef", "name", "contentsUrl"}
        assert entity["entityRef"] == encode_segment(normalize_entity_name(entity["name"]))
        assert entity["contentsUrl"].startswith(f"/api/v1/{entity['category']}/")
    assert lines[-1] == {"type": "end", "status": "success"}


def test_files_directly_under_root_and_category_are_not_entities(
    monkeypatch: pytest.MonkeyPatch, para_root: Path
) -> None:
    """Files sitting directly under the root or a category folder are not
    entities: only immediate child directories are."""
    _write(para_root / "README.md")
    _write(para_root / "Projects" / "loose.md")
    _write(_entity(para_root, "Projects", "Travel") / "plan.md")
    app = _app(monkeypatch, _record("markdown", para_root))
    with TestClient(app) as client:
        lines = _stream(client, "/api/v1/entities")

    result = _result(lines, "markdown")
    assert result["status"] == "success"
    assert _entity_pairs(result) == {("projects", "Travel")}


def test_missing_categories_contribute_no_entities(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    """A category folder that does not exist contributes no entities and no
    error: the read still succeeds over the categories that do exist."""
    root = tmp_path / "PARA"
    (root / "Projects").mkdir(parents=True)
    _write(_entity(root, "Projects", "Travel") / "plan.md")
    app = _app(monkeypatch, _record("markdown", root))
    with TestClient(app) as client:
        lines = _stream(client, "/api/v1/entities")

    result = _result(lines, "markdown")
    assert result["status"] == "success"
    assert result["errors"] == []
    assert _entity_pairs(result) == {("projects", "Travel")}
    assert lines[-1] == {"type": "end", "status": "success"}


def test_symlinks_are_ignored_at_category_and_entity_level(
    monkeypatch: pytest.MonkeyPatch, para_root: Path, tmp_path: Path
) -> None:
    """Symlinks below the root are ignored everywhere, including links that
    point inside the root: a symlinked category folder contributes no
    entities, and a symlinked entity directory is not listed."""
    outside = tmp_path / "outside"
    _write(_entity(outside, "Archives", "Shadow") / "old.md")
    shutil.rmtree(para_root / "Archives")  # replace the real folder with a link
    os.symlink(outside / "Archives", para_root / "Archives")  # category link
    real = _entity(para_root, "Projects", "Travel")
    _write(real / "plan.md")
    os.symlink(real, para_root / "Projects" / "Travel Link")  # entity link
    app = _app(monkeypatch, _record("markdown", para_root))
    with TestClient(app) as client:
        lines = _stream(client, "/api/v1/entities")

    result = _result(lines, "markdown")
    assert result["status"] == "success"
    assert _entity_pairs(result) == {("projects", "Travel")}


def test_missing_root_is_a_read_error(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    """A configured root that does not exist fails the whole read: the
    provider establishes neither entities nor their absence."""
    app = _app(monkeypatch, _record("markdown", tmp_path / "absent"))
    with TestClient(app) as client:
        lines = _stream(client, "/api/v1/entities")

    result = _result(lines, "markdown")
    assert result["status"] == "failed"
    assert result["entities"] == []
    (error,) = result["errors"]
    assert set(error) == {"code", "message"}  # whole-read error: no entity scope
    assert error["code"] == "provider_read_failed"
    assert error["message"]
    assert lines[-1] == {"type": "end", "status": "failed"}


def test_root_that_is_a_file_is_a_read_error(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    """The root must be a real directory: a regular file at the root path
    fails the whole read."""
    root = tmp_path / "PARA"
    root.write_text("not a directory")
    app = _app(monkeypatch, _record("markdown", root))
    with TestClient(app) as client:
        lines = _stream(client, "/api/v1/entities")

    result = _result(lines, "markdown")
    assert result["status"] == "failed"
    assert result["errors"][0]["code"] == "provider_read_failed"
    assert lines[-1] == {"type": "end", "status": "failed"}


def test_category_that_is_a_file_is_a_read_error(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    """A category path that exists but is not a directory fails the whole
    read (a missing category folder, by contrast, contributes nothing)."""
    root = tmp_path / "PARA"
    root.mkdir()
    (root / "Projects").write_text("not a directory")
    _write(_entity(root, "Areas", "Health") / "Index.md")
    app = _app(monkeypatch, _record("markdown", root))
    with TestClient(app) as client:
        lines = _stream(client, "/api/v1/entities")

    result = _result(lines, "markdown")
    assert result["status"] == "failed"
    assert result["entities"] == []
    assert result["errors"][0]["code"] == "provider_read_failed"
    assert lines[-1] == {"type": "end", "status": "failed"}


@pytest.mark.parametrize(
    "settings",
    [
        pytest.param({}, id="missing-root"),
        pytest.param({"root": ""}, id="blank-root"),
        pytest.param({"root": "relative/para"}, id="relative-root"),
        pytest.param({"root": 42}, id="non-string-root"),
        pytest.param({"root": None}, id="null-root"),
    ],
)
def test_factory_rejects_invalid_roots(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, settings: dict[str, Any]
) -> None:
    """The factory validates the root's shape only: a missing, blank,
    relative, or non-string root makes the Provider unavailable (its record
    stays on the start line, without ``sourceAppName``)."""
    app = _app(monkeypatch, {"id": "markdown", "displayName": "Markdown", "plugin": "markdown", "settings": settings})
    with TestClient(app) as client:
        lines = _stream(client, "/api/v1/entities")

    (start,) = [line for line in lines if line["type"] == "start"]
    assert start["providers"] == [{"id": "markdown", "displayName": "Markdown"}]
    result = _result(lines, "markdown")
    assert result["status"] == "failed"
    assert result["errors"][0]["code"] == "provider_unavailable"
    assert lines[-1] == {"type": "end", "status": "failed"}


# --------------------------------------------------------------------------
# Entity contents: recursive note discovery, case-insensitive .md.
# --------------------------------------------------------------------------


def test_contents_lists_markdown_notes_recursive_case_insensitive(
    monkeypatch: pytest.MonkeyPatch, para_root: Path
) -> None:
    """Every regular file below an entity whose name ends in ``.md`` — in any
    case — is listed as a note at its entity-relative path, nested directories
    included, sorted by path, with the file's own name as title and a
    last-modified time. Files with any other extension are not notes, and the
    plugin reports no files or task lists (its capability is notes only)."""
    travel = _entity(para_root, "Projects", "Travel")
    _write(travel / "Notes" / "Index.md", b"# Index\n")
    _write(travel / "notes.MD", b"# Upper\n")
    _write(travel / "sub" / "deep.Md", b"# Deep\n")
    _write(travel / "plan.txt", b"not a note\n")
    _write(travel / "readme.markdown", b"not a .md name\n")
    _write(travel / "Files" / "Checklist.pdf", b"%PDF-1.4\n")
    (travel / "folder.md").mkdir()  # a directory named like a note is not one
    app = _app(monkeypatch, _record("markdown", para_root))
    with TestClient(app) as client:
        lines = _stream(client, "/api/v1/projects/travel")

    result = _result(lines, "markdown")
    assert result["status"] == "success"
    assert result["errors"] == []
    assert result["files"] == []
    assert result["taskLists"] == []
    assert [item["relativePath"] for item in result["notes"]] == [
        "Notes/Index.md",
        "notes.MD",
        "sub/deep.Md",
    ]
    for item in result["notes"]:
        assert set(item) <= {
            "title",
            "relativePath",
            "sourceUrl",
            "createdAt",
            "lastModifiedAt",
            "bodyUrl",
        }
        # The folder is the source: no source URL, no creation time.
        assert "sourceUrl" not in item
        assert "createdAt" not in item
        assert item["bodyUrl"] == (
            f"/api/v1/projects/travel/notes/markdown/"
            f"{encode_relative_path(item['relativePath'])}"
        )
    index = result["notes"][0]
    assert index["title"] == "Index.md"
    modified = datetime.fromisoformat(index["lastModifiedAt"])
    assert modified.tzinfo is not None
    assert lines[-1] == {"type": "end", "status": "success"}


def test_empty_entity_reads_as_present_and_empty(
    monkeypatch: pytest.MonkeyPatch, para_root: Path
) -> None:
    """An entity directory with no notes confirms presence with empty
    contents — not absence."""
    _entity(para_root, "Projects", "Empty")
    app = _app(monkeypatch, _record("markdown", para_root))
    with TestClient(app) as client:
        lines = _stream(client, "/api/v1/projects/Empty")

    result = _result(lines, "markdown")
    assert result == {
        "type": "provider",
        "providerId": "markdown",
        "status": "success",
        "files": [],
        "notes": [],
        "taskLists": [],
        "errors": [],
    }
    assert lines[-1] == {"type": "end", "status": "success"}


def test_unknown_entity_is_absent(monkeypatch: pytest.MonkeyPatch, para_root: Path) -> None:
    """An entity the folder tree does not contain is confirmed absent."""
    _write(_entity(para_root, "Projects", "Travel") / "plan.md")
    app = _app(monkeypatch, _record("markdown", para_root))
    with TestClient(app) as client:
        lines = _stream(client, "/api/v1/projects/Nope")

    result = _result(lines, "markdown")
    assert result["status"] == "absent"
    assert result["files"] == [] and result["notes"] == [] and result["taskLists"] == []
    assert result["errors"] == []
    assert lines[-1] == {"type": "end", "status": "absent"}


def test_symlinked_notes_are_not_listed(
    monkeypatch: pytest.MonkeyPatch, para_root: Path, tmp_path: Path
) -> None:
    """Only regular files below the entity are notes: a symlinked note and a
    symlinked directory of notes are ignored even when their targets exist
    and are readable."""
    target = tmp_path / "target"
    _write(target / "outside.md")
    travel = _entity(para_root, "Projects", "Travel")
    _write(travel / "real.md")
    os.symlink(target / "outside.md", travel / "link.md")
    os.symlink(target, travel / "linkdir")
    app = _app(monkeypatch, _record("markdown", para_root))
    with TestClient(app) as client:
        lines = _stream(client, "/api/v1/projects/travel")

    result = _result(lines, "markdown")
    assert result["status"] == "success"
    assert [item["relativePath"] for item in result["notes"]] == ["real.md"]
    assert result["errors"] == []


def test_entity_directory_is_resolved_by_normalized_name(
    monkeypatch: pytest.MonkeyPatch, para_root: Path
) -> None:
    """The item routes pass the normalized entity name: a directory whose
    spelling differs (extra whitespace) is found through the contract's
    normalization, and the list stream reports the directory's own spelling
    with the canonical ``entityRef``."""
    entity = _entity(para_root, "Projects", "Website  Redesign")
    _write(entity / "brief.md")
    app = _app(monkeypatch, _record("markdown", para_root))
    with TestClient(app) as client:
        lines = _stream(client, "/api/v1/entities")
    listed = _result(lines, "markdown")["entities"]
    (entity_line,) = listed
    assert entity_line["name"] == "Website  Redesign"
    assert entity_line["entityRef"] == encode_segment("website redesign")

    with TestClient(app) as client:
        lines = _stream(client, f"/api/v1/projects/{entity_line['entityRef']}")
    result = _result(lines, "markdown")
    assert result["status"] == "success"
    assert [item["relativePath"] for item in result["notes"]] == ["brief.md"]


def test_shared_root_serves_the_same_file_as_file_and_note(
    monkeypatch: pytest.MonkeyPatch, para_root: Path
) -> None:
    """Issue #15 documents independent Providers over one shared root: the
    File plugin lists the ``.md`` file as a file, the Markdown plugin lists
    the same file as a note, and both enumerate the same entities. The
    providers do not interfere — each serves only its own capability."""
    travel = _entity(para_root, "Projects", "Travel")
    _write(travel / "plan.md", b"# The plan\n")
    app = _app(
        monkeypatch,
        {"id": "files", "displayName": "Files", "plugin": "file", "settings": {"root": str(para_root)}},
        _record("markdown", para_root),
    )
    with TestClient(app) as client:
        lines = _stream(client, "/api/v1/projects/travel")

    files_result = _result(lines, "files")
    assert files_result["status"] == "success"
    assert [item["relativePath"] for item in files_result["files"]] == ["plan.md"]
    assert files_result["notes"] == []

    notes_result = _result(lines, "markdown")
    assert notes_result["status"] == "success"
    assert [item["relativePath"] for item in notes_result["notes"]] == ["plan.md"]
    assert notes_result["notes"][0]["title"] == "plan.md"
    assert notes_result["files"] == []
    assert lines[-1] == {"type": "end", "status": "success"}


# --------------------------------------------------------------------------
# Note bodies: exact UTF-8 source, absence vs failure on the body route.
# --------------------------------------------------------------------------


def test_note_body_returns_the_exact_utf8_markdown(
    monkeypatch: pytest.MonkeyPatch, para_root: Path
) -> None:
    """The body route serves the file's unrendered UTF-8 source: no vault
    markers or frontmatter are required, unresolved Obsidian syntax stays in
    the body, and empty notes are valid bodies."""
    travel = _entity(para_root, "Projects", "Travel")
    source = (
        "# Travel\n\n"
        "See [[Trip Details]] and ![[map.png]], ==highlighted==, and a %%hidden%% comment.\n\n"
        "- [x] Pack\n- [ ] Go\n\n"
        "café — ünïcödé ✓\n"
    )
    _write(travel / "Notes" / "Index.md", source.encode("utf-8"))
    app = _app(monkeypatch, _record("markdown", para_root))
    with TestClient(app) as client:
        lines = _stream(client, "/api/v1/projects/travel")
        body_url = _result(lines, "markdown")["notes"][0]["bodyUrl"]
        response = client.get(body_url)

    assert response.status_code == 200
    assert response.headers["cache-control"] == "no-store"
    assert response.headers["content-type"].startswith("application/json")
    assert response.json() == {"markdown": source}


def test_empty_note_body_is_an_empty_string(
    monkeypatch: pytest.MonkeyPatch, para_root: Path
) -> None:
    """An empty UTF-8 file is a valid empty note: the body route answers 200
    with the empty string, it does not confirm absence."""
    travel = _entity(para_root, "Projects", "Travel")
    _write(travel / "empty.md", b"")
    app = _app(monkeypatch, _record("markdown", para_root))
    with TestClient(app) as client:
        lines = _stream(client, "/api/v1/projects/travel")
        body_url = _result(lines, "markdown")["notes"][0]["bodyUrl"]
        response = client.get(body_url)

    assert response.status_code == 200
    assert response.json() == {"markdown": ""}


def test_removed_note_after_listing_is_not_found(
    monkeypatch: pytest.MonkeyPatch, para_root: Path
) -> None:
    """A note removed after the listing was produced: the read confirms
    absence (404), it does not fail the read."""
    travel = _entity(para_root, "Projects", "Travel")
    removed = _write(travel / "Gone.md", b"# Temporary\n")
    app = _app(monkeypatch, _record("markdown", para_root))
    with TestClient(app) as client:
        lines = _stream(client, "/api/v1/projects/travel")
        body_url = _result(lines, "markdown")["notes"][0]["bodyUrl"]
        removed.unlink()
        problem = _problem(client, body_url)

    assert problem["status"] == 404
    assert problem["code"] == "note_not_found"
    assert problem["detail"]


def test_invalid_utf8_note_body_fails_the_read(
    monkeypatch: pytest.MonkeyPatch, para_root: Path
) -> None:
    """A note whose bytes are not valid UTF-8 fails the direct read: the
    plugin serves unrendered source only, never a lossy re-encoding."""
    travel = _entity(para_root, "Projects", "Travel")
    _write(travel / "broken.md", b"# Broken\n\n\xff\xfe not utf-8\n")
    app = _app(monkeypatch, _record("markdown", para_root))
    with TestClient(app) as client:
        lines = _stream(client, "/api/v1/projects/travel")
        body_url = (
            "/api/v1/projects/travel/notes/markdown/"
            + encode_relative_path("broken.md")
        )
        problem = _problem(client, body_url)

    assert problem["status"] == 502
    assert problem["code"] == "provider_read_failed"
    assert problem["detail"]


def test_directory_at_a_note_path_fails_the_read(
    monkeypatch: pytest.MonkeyPatch, para_root: Path
) -> None:
    """Only regular files serve note bodies: a directory sitting at the
    requested path exists, so the read fails rather than confirming
    absence."""
    travel = _entity(para_root, "Projects", "Travel")
    (travel / "folder.md").mkdir()
    app = _app(monkeypatch, _record("markdown", para_root))
    with TestClient(app) as client:
        url = (
            "/api/v1/projects/travel/notes/markdown/"
            + encode_relative_path("folder.md")
        )
        problem = _problem(client, url)

    assert problem["status"] == 502
    assert problem["code"] == "provider_read_failed"


def test_symlink_substituted_after_listing_fails_the_read(
    monkeypatch: pytest.MonkeyPatch, para_root: Path, tmp_path: Path
) -> None:
    """A regular note replaced by a symlink after the listing was produced:
    the read-time no-symlink enforcement fails the read (502), it does not
    serve the linked bytes nor confirm absence."""
    target = tmp_path / "target"
    _write(target / "swapped.md", b"# Linked bytes\n")
    travel = _entity(para_root, "Projects", "Travel")
    swapped = _write(travel / "swapped.md", b"# Original bytes\n")
    app = _app(monkeypatch, _record("markdown", para_root))
    with TestClient(app) as client:
        lines = _stream(client, "/api/v1/projects/travel")
        body_url = _result(lines, "markdown")["notes"][0]["bodyUrl"]
        swapped.unlink()
        os.symlink(target / "swapped.md", swapped)
        problem = _problem(client, body_url)

    assert problem["status"] == 502
    assert problem["code"] == "provider_read_failed"
    assert problem["detail"]


def test_encoded_traversal_path_is_rejected_by_the_plugin(
    monkeypatch: pytest.MonkeyPatch, para_root: Path
) -> None:
    """The reference layer decodes an encoded ``..`` segment without
    rejecting it (it is not a literal ``..``), so the plugin must reject the
    traversal itself: the read fails, never serving bytes outside the
    entity."""
    travel = _entity(para_root, "Projects", "Travel")
    _write(travel / "real.md")
    _write(para_root.parent / "secret.md", b"outside the entity\n")
    app = _app(monkeypatch, _record("markdown", para_root))
    with TestClient(app) as client:
        # ``~Li4`` is the canonical encoding of ``..``: it decodes to a
        # literal ``..`` segment, which passes the reference layer.
        problem = _problem(client, "/api/v1/projects/travel/notes/markdown/~Li4")

    assert problem["status"] == 502
    assert problem["code"] == "provider_read_failed"


def test_fifo_at_a_note_path_fails_the_read(
    monkeypatch: pytest.MonkeyPatch, para_root: Path
) -> None:
    """A FIFO planted at a note-style path is not a regular file: the read
    fails instead of confirming absence. The open is non-blocking, so a
    writer-less FIFO cannot wedge the worker thread (a blocking open would
    hang the process)."""
    travel = _entity(para_root, "Projects", "Travel")
    _write(travel / "open.md", b"# Readable\n")
    os.mkfifo(travel / "pipe.md")
    os.chmod(travel / "pipe.md", 0o644)
    app = _app(monkeypatch, _record("markdown", para_root))
    with TestClient(app) as client:
        url = "/api/v1/projects/travel/notes/markdown/" + encode_relative_path("pipe.md")
        problem = _problem(client, url)

    assert problem["status"] == 502
    assert problem["code"] == "provider_read_failed"


# --------------------------------------------------------------------------
# Python boundary: the activated plugin instance (never imported directly).
# --------------------------------------------------------------------------


def _activated_runtime(root: Path, record_id: str = "markdown") -> ProviderRuntime:
    """Activate the real Markdown plugin through the runtime over ``root``."""
    records = parse_provider_records(json.dumps([_record(record_id, root)]))
    runtime = ProviderRuntime(records, timeout_seconds=15.0)
    asyncio.run(runtime.activate())
    return runtime


def _active(runtime: ProviderRuntime) -> ActiveProvider:
    (provider,) = runtime.select(None)
    assert isinstance(provider, ActiveProvider)
    return provider


def test_instance_reports_its_name_and_notes_capability(para_root: Path) -> None:
    """The plugin identifies itself and declares the notes capability only:
    file downloads and task lists belong to other providers."""
    runtime = _activated_runtime(para_root)
    instance = _active(runtime).instance

    assert instance.source_app_name == "PARA Notes"
    assert instance.capabilities == frozenset({"notes"})


def test_open_file_reports_absence_for_the_unsupported_kind(para_root: Path) -> None:
    """Files are an unsupported content kind: every direct file open reports
    absence, even where a same-named note exists."""
    travel = _entity(para_root, "Projects", "Travel")
    _write(travel / "note.md", b"# Travel\n")
    runtime = _activated_runtime(para_root)
    instance = _active(runtime).instance

    async def enter(entity: tuple[str, str], relative_path: str) -> object:
        context = instance.open_file(entity, relative_path)
        return await context.__aenter__()

    assert asyncio.run(enter(("projects", "travel"), "note.md")) is None
    assert asyncio.run(enter(("projects", "travel"), "missing.md")) is None
    assert asyncio.run(enter(("projects", "nope"), "Any/Path.md")) is None


@pytest.mark.parametrize(
    "relative_path",
    [
        pytest.param("", id="empty"),
        pytest.param(".", id="dot"),
        pytest.param("..", id="dotdot"),
        pytest.param("../secret.md", id="parent-traversal"),
        pytest.param("Docs/../../secret.md", id="nested-traversal"),
        pytest.param("a//b.md", id="empty-segment"),
        pytest.param("/etc/passwd", id="absolute-posix"),
        pytest.param("a/./b.md", id="dot-segment"),
        pytest.param("a/", id="trailing-slash"),
        pytest.param("/", id="root"),
    ],
)
def test_unsafe_relative_paths_are_rejected_before_filesystem_access(
    para_root: Path, relative_path: str
) -> None:
    """The plugin enforces the path contract itself on both item reads: an
    absolute, empty, dotted, or traversal path is rejected before any
    filesystem access."""
    runtime = _activated_runtime(para_root)
    instance = _active(runtime).instance

    with pytest.raises(ValueError):
        asyncio.run(instance.read_note(("projects", "travel"), relative_path))
    with pytest.raises(ValueError):
        instance.open_file(("projects", "travel"), relative_path)


def test_read_note_returns_exact_text_and_empty_bodies(para_root: Path) -> None:
    """A note read yields the file's exact UTF-8 text; an empty file is the
    empty string; a missing note or entity confirms absence."""
    travel = _entity(para_root, "Projects", "Travel")
    source = "# Deep\n\ncafé — ünïcödé\n- [ ] Pack\n"
    _write(travel / "Docs" / "deep.md", source.encode("utf-8"))
    _write(travel / "empty.md", b"")
    runtime = _activated_runtime(para_root)
    instance = _active(runtime).instance

    assert asyncio.run(instance.read_note(("projects", "travel"), "Docs/deep.md")) == source
    assert asyncio.run(instance.read_note(("projects", "travel"), "empty.md")) == ""
    assert asyncio.run(instance.read_note(("projects", "travel"), "missing.md")) is None
    assert asyncio.run(instance.read_note(("resources", "travel"), "anything.md")) is None


def test_read_note_fails_on_invalid_utf8(para_root: Path) -> None:
    """Invalid UTF-8 fails the read at the Python boundary too: the plugin
    never re-encodes or substitutes bytes."""
    travel = _entity(para_root, "Projects", "Travel")
    _write(travel / "broken.md", b"\xff\xfe\x00bad utf-8")
    runtime = _activated_runtime(para_root)
    instance = _active(runtime).instance

    with pytest.raises(UnicodeDecodeError):
        asyncio.run(instance.read_note(("projects", "travel"), "broken.md"))


def test_reads_fail_when_the_root_disappears(para_root: Path) -> None:
    """The root is checked per read: removing it after activation turns the
    next reads into failures (a read error), never into absence."""
    _write(_entity(para_root, "Projects", "Travel") / "plan.md")
    runtime = _activated_runtime(para_root)
    instance = _active(runtime).instance

    assert asyncio.run(instance.read_entity(("projects", "travel"))) is not None
    shutil.rmtree(para_root)

    with pytest.raises(OSError):
        asyncio.run(instance.list_entities())
    with pytest.raises(OSError):
        asyncio.run(instance.read_entity(("projects", "travel")))
    with pytest.raises(OSError):
        asyncio.run(instance.read_note(("projects", "travel"), "plan.md"))


def test_ambiguous_entity_lookup_fails_the_read(para_root: Path) -> None:
    """A category holding two spellings that normalize onto one key makes a
    direct lookup ambiguous: the contract requires raising
    ``ProviderContractError`` instead of silently resolving to one directory.
    The plugin imports the declarations from the dashboard's public module
    ``para_dashboard.provider``, so it raises the dashboard's own class: the
    test pins the raised type by identity, the same identity the runtime
    uses to recognize a contract violation (``provider_contract_error``)."""
    _write(_entity(para_root, "Projects", "Travel") / "upper.md")
    _write(_entity(para_root, "Projects", "travel") / "lower.md")
    runtime = _activated_runtime(para_root)
    instance = _active(runtime).instance

    with pytest.raises(ProviderContractError):
        asyncio.run(instance.read_entity(("projects", "Travel")))

    # The note body fails the same way — it must not confirm absence for a
    # note that exists in the sibling directory.
    with pytest.raises(ProviderContractError):
        asyncio.run(instance.read_note(("projects", "Travel"), "lower.md"))


# --------------------------------------------------------------------------
# Scoped permission failures under an unprivileged process.
# --------------------------------------------------------------------------

_PROBE_SOURCE = """\
import asyncio
import json
import sys

from para_dashboard.runtime import ProviderRuntime, parse_provider_records


async def main() -> dict:
    root = sys.argv[1]
    paths = sys.argv[2:]
    records = [
        {
            "id": "markdown",
            "displayName": "Markdown",
            "plugin": "markdown",
            "settings": {"root": root},
        }
    ]
    runtime = ProviderRuntime(
        parse_provider_records(json.dumps(records)), timeout_seconds=15.0
    )
    await runtime.activate()
    (provider,) = runtime.select(None)
    report: dict = {}
    listing = await runtime.list_entities(provider)
    report["list"] = {
        "status": listing.status,
        "entities": sorted(
            entity.category + "/" + entity.name for entity in listing.entities
        ),
        "errors": sorted(error.code for error in listing.errors),
    }
    contents = await runtime.read_entity(provider, ("projects", "alpha"))
    report["contents"] = {
        "status": contents.status,
        "notes": sorted(item.relative_path for item in contents.notes),
        "errors": [
            {"code": error.code, "section": error.section}
            for error in contents.errors
        ],
    }
    reads: dict = {}
    for relative_path in paths:
        outcome = await runtime.read_note(provider, ("projects", "alpha"), relative_path)
        entry: dict = {"status": outcome.status}
        if outcome.status == "success":
            entry["markdown"] = outcome.markdown
        else:
            entry["codes"] = sorted(error.code for error in outcome.errors)
        reads[relative_path] = entry
    report["reads"] = reads
    return report


print(json.dumps(asyncio.run(main())))
"""


def _unprivileged_argv(command: list[str]) -> list[str]:
    """Run a command as an unprivileged user. The suite may run as root,
    where ``chmod 000`` alone would not block reads, so the probe drops to
    ``nobody`` via ``setpriv``; an already-unprivileged suite runs as-is."""
    if os.geteuid() != 0:
        return command
    if shutil.which("setpriv") is None:
        pytest.skip("permission tests need setpriv to drop privileges under root")
    return ["setpriv", "--reuid=65534", "--regid=65534", "--clear-groups", *command]


@pytest.fixture
def unprivileged_base() -> Iterator[Path]:
    """A world-readable base tree for the probe, under the system temp
    directory: every path component must stay traversable by the unprivileged
    probe, and pytest's own ``tmp_path`` sits under an owner-only directory,
    which would block it before the test's permissions even matter. The
    system temp directory (``/tmp`` by default) is world-traversable on any
    machine, so the probe's drop to an unprivileged user works everywhere."""
    base = Path(tempfile.mkdtemp(prefix="markdown-provider-perm-"))
    os.chmod(base, 0o755)
    try:
        yield base
    finally:
        shutil.rmtree(base, ignore_errors=True)


def _run_probe(base: Path, *relative_paths: str) -> dict[str, Any]:
    """Run the probe script unprivileged against ``base``; return its report."""
    script_dir = Path(tempfile.mkdtemp(prefix="markdown-provider-probe-"))
    script = script_dir / "probe.py"
    script.write_text(_PROBE_SOURCE)
    os.chmod(script, 0o644)
    os.chmod(script_dir, 0o755)  # the unprivileged probe must traverse into it
    try:
        completed = subprocess.run(
            _unprivileged_argv([sys.executable, str(script), str(base), *relative_paths]),
            capture_output=True,
            text=True,
            timeout=120,
        )
        assert completed.returncode == 0, completed.stderr
        return json.loads(completed.stdout)
    finally:
        shutil.rmtree(script_dir, ignore_errors=True)


def test_unreadable_nested_directory_keeps_readable_siblings(
    unprivileged_base: Path,
) -> None:
    """As an unprivileged user: a nested directory that cannot be read does
    not sink the entity — the readable notes survive and the failure is
    reported as one notes-section issue; the unreadable note itself fails
    its read, and a missing note confirms absence."""
    alpha = unprivileged_base / "Projects" / "alpha"
    _write(alpha / "open.md", b"# Readable\n")
    secret = alpha / "secret"
    _write(secret / "hidden.md", b"# Hidden\n")
    os.chmod(secret, 0o000)

    report = _run_probe(unprivileged_base, "open.md", "secret/hidden.md", "missing.md")

    assert report["list"] == {
        "status": "success",
        "entities": ["projects/alpha"],
        "errors": [],
    }
    assert report["contents"]["status"] == "partial"
    assert report["contents"]["notes"] == ["open.md"]
    assert report["contents"]["errors"] == [
        {"code": "provider_read_failed", "section": "notes"}
    ]
    assert report["reads"]["open.md"] == {
        "status": "success",
        "markdown": "# Readable\n",
    }
    assert report["reads"]["secret/hidden.md"]["status"] == "failed"
    assert report["reads"]["secret/hidden.md"]["codes"] == ["provider_read_failed"]
    assert report["reads"]["missing.md"]["status"] == "absent"


def test_unreadable_note_is_listed_but_fails_its_read(
    unprivileged_base: Path,
) -> None:
    """As an unprivileged user: a note the user cannot read is still a
    regular ``.md`` file of the entity — its metadata comes from the
    directory — but reading its body fails the read instead of serving
    source or confirming absence."""
    alpha = unprivileged_base / "Projects" / "alpha"
    locked = _write(alpha / "locked.md", b"# Locked\n")
    os.chmod(locked, 0o000)
    _write(alpha / "open.md", b"# Readable\n")

    report = _run_probe(unprivileged_base, "locked.md", "open.md")

    assert report["contents"]["status"] == "success"
    assert report["contents"]["notes"] == ["locked.md", "open.md"]
    assert report["reads"]["locked.md"]["status"] == "failed"
    assert report["reads"]["locked.md"]["codes"] == ["provider_read_failed"]
    assert report["reads"]["open.md"] == {
        "status": "success",
        "markdown": "# Readable\n",
    }