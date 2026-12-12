"""Tests for the bundled File provider plugin (issue #24, ``providers/file``).

Like the stream tests, these drive ``create_app()`` through real HTTP with
the real File plugin installed through its entry point, so deployment
configuration, plugin loading, and the plugin's filesystem behavior are
exercised together against real folders (issue #15's layout rules: the four
category folders, entity subdirectories, regular files only, symlinks
ignored, no traversal). The plugin is never imported by the tests — it is
reached through the ``file`` entry point exactly as a deployment loads it.

The Python-boundary semantics (factory shape validation, traversal rejection,
absence vs failure on open) are pinned on the activated runtime instance, and
the scoped permission failures run under an unprivileged process (the suite
runs as root here, where ``chmod 000`` alone would not block reads).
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
    """One deployment record for the File plugin."""
    record: dict[str, Any] = {
        "id": record_id,
        "displayName": record_id.title(),
        "plugin": "file",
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
    """Every immediate child directory of the four exact category folders is
    an entity — including entities with no files — reported under the
    lowercase contract categories with the directory's own spelling."""
    _write(_entity(para_root, "Projects", "Travel") / "Files" / "Checklist.pdf", b"%PDF-1.4\n")
    _entity(para_root, "Projects", "Website Redesign")  # empty entity
    _write(_entity(para_root, "Areas", "Health") / "Notes" / "Index.md", b"# Health\n")
    _entity(para_root, "Areas", "Gym Membership")  # empty entity
    _entity(para_root, "Resources", "Recipe Index")  # empty entity
    _write(_entity(para_root, "Archives", "2024 Backups") / "backup.tar", b"tar bytes")
    app = _app(monkeypatch, _record("files", para_root))
    with TestClient(app) as client:
        lines = _stream(client, "/api/v1/entities")

    (start,) = [line for line in lines if line["type"] == "start"]
    assert start["providers"] == [
        {"id": "files", "displayName": "Files", "sourceAppName": "PARA Files"}
    ]
    result = _result(lines, "files")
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
    _write(para_root / "Projects" / "loose.txt")
    _write(_entity(para_root, "Projects", "Travel") / "plan.md")
    app = _app(monkeypatch, _record("files", para_root))
    with TestClient(app) as client:
        lines = _stream(client, "/api/v1/entities")

    result = _result(lines, "files")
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
    app = _app(monkeypatch, _record("files", root))
    with TestClient(app) as client:
        lines = _stream(client, "/api/v1/entities")

    result = _result(lines, "files")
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
    _write(_entity(outside, "Archives", "Shadow") / "old.txt")
    shutil.rmtree(para_root / "Archives")  # replace the real folder with a link
    os.symlink(outside / "Archives", para_root / "Archives")  # category link
    real = _entity(para_root, "Projects", "Travel")
    _write(real / "plan.md")
    os.symlink(real, para_root / "Projects" / "Travel Link")  # entity link
    app = _app(monkeypatch, _record("files", para_root))
    with TestClient(app) as client:
        lines = _stream(client, "/api/v1/entities")

    result = _result(lines, "files")
    assert result["status"] == "success"
    assert _entity_pairs(result) == {("projects", "Travel")}


def test_missing_root_is_a_read_error(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    """A configured root that does not exist fails the whole read: the
    provider establishes neither entities nor their absence."""
    app = _app(monkeypatch, _record("files", tmp_path / "absent"))
    with TestClient(app) as client:
        lines = _stream(client, "/api/v1/entities")

    result = _result(lines, "files")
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
    app = _app(monkeypatch, _record("files", root))
    with TestClient(app) as client:
        lines = _stream(client, "/api/v1/entities")

    result = _result(lines, "files")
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
    app = _app(monkeypatch, _record("files", root))
    with TestClient(app) as client:
        lines = _stream(client, "/api/v1/entities")

    result = _result(lines, "files")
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
    app = _app(monkeypatch, {"id": "files", "displayName": "Files", "plugin": "file", "settings": settings})
    with TestClient(app) as client:
        lines = _stream(client, "/api/v1/entities")

    (start,) = [line for line in lines if line["type"] == "start"]
    assert start["providers"] == [{"id": "files", "displayName": "Files"}]
    result = _result(lines, "files")
    assert result["status"] == "failed"
    assert result["errors"][0]["code"] == "provider_unavailable"
    assert lines[-1] == {"type": "end", "status": "failed"}


# --------------------------------------------------------------------------
# Entity contents: recursive file discovery and metadata.
# --------------------------------------------------------------------------


def test_contents_lists_regular_files_recursive_with_metadata(
    monkeypatch: pytest.MonkeyPatch, para_root: Path
) -> None:
    """Every regular file below an entity is listed at its entity-relative
    path, nested directories included, sorted by path, with the file's own
    name as title, its exact size, a last-modified time, and a guessed media
    type — no source URL and no creation time (the folder is the source)."""
    travel = _entity(para_root, "Projects", "Travel")
    _write(travel / "Files" / "Checklist.pdf", b"%PDF-1.4 bytes\n")
    _write(travel / "Docs" / "sub" / "notes.txt", b"nested notes\n")
    _write(travel / "top.md", b"# Travel\n")
    app = _app(monkeypatch, _record("files", para_root))
    with TestClient(app) as client:
        lines = _stream(client, "/api/v1/projects/travel")

    result = _result(lines, "files")
    assert result["status"] == "success"
    assert result["errors"] == []
    assert result["notes"] == []
    assert result["taskLists"] == []
    assert [item["relativePath"] for item in result["files"]] == [
        "Docs/sub/notes.txt",
        "Files/Checklist.pdf",
        "top.md",
    ]
    top = result["files"][2]
    assert top["title"] == "top.md"
    assert top["sizeBytes"] == len(b"# Travel\n")
    assert top["mimeType"] == "text/markdown"
    assert "sourceUrl" not in top
    assert "createdAt" not in top
    modified = datetime.fromisoformat(top["lastModifiedAt"])
    assert modified.tzinfo is not None
    for item in result["files"]:
        assert set(item) <= {
            "title",
            "relativePath",
            "sourceUrl",
            "createdAt",
            "lastModifiedAt",
            "downloadUrl",
            "sizeBytes",
            "mimeType",
        }
        assert item["downloadUrl"].startswith(
            f"/api/v1/projects/{encode_segment('travel')}/files/files/"
        )
    assert result["files"][0]["mimeType"] == "text/plain"
    assert result["files"][1]["mimeType"] == "application/pdf"
    assert lines[-1] == {"type": "end", "status": "success"}


def test_empty_entity_reads_as_present_and_empty(
    monkeypatch: pytest.MonkeyPatch, para_root: Path
) -> None:
    """An entity directory with no files confirms presence with empty
    contents — not absence."""
    _entity(para_root, "Projects", "Empty")
    app = _app(monkeypatch, _record("files", para_root))
    with TestClient(app) as client:
        lines = _stream(client, "/api/v1/projects/Empty")

    result = _result(lines, "files")
    assert result == {
        "type": "provider",
        "providerId": "files",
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
    app = _app(monkeypatch, _record("files", para_root))
    with TestClient(app) as client:
        lines = _stream(client, "/api/v1/projects/Nope")

    result = _result(lines, "files")
    assert result["status"] == "absent"
    assert result["files"] == [] and result["notes"] == [] and result["taskLists"] == []
    assert result["errors"] == []
    assert lines[-1] == {"type": "end", "status": "absent"}


def test_symlinked_files_are_not_listed(
    monkeypatch: pytest.MonkeyPatch, para_root: Path, tmp_path: Path
) -> None:
    """Only regular files are listed: a symlinked file and a symlinked
    directory below an entity are ignored even when their targets exist and
    are readable."""
    target = tmp_path / "target"
    _write(target / "outside.txt")
    travel = _entity(para_root, "Projects", "Travel")
    _write(travel / "real.txt")
    os.symlink(target / "outside.txt", travel / "link.txt")
    os.symlink(target, travel / "linkdir")
    app = _app(monkeypatch, _record("files", para_root))
    with TestClient(app) as client:
        lines = _stream(client, "/api/v1/projects/travel")

    result = _result(lines, "files")
    assert result["status"] == "success"
    assert [item["relativePath"] for item in result["files"]] == ["real.txt"]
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
    app = _app(monkeypatch, _record("files", para_root))
    with TestClient(app) as client:
        lines = _stream(client, "/api/v1/entities")
    listed = _result(lines, "files")["entities"]
    (entity_line,) = listed
    assert entity_line["name"] == "Website  Redesign"
    assert entity_line["entityRef"] == encode_segment("website redesign")

    with TestClient(app) as client:
        lines = _stream(client, f"/api/v1/projects/{entity_line['entityRef']}")
    result = _result(lines, "files")
    assert result["status"] == "success"
    assert [item["relativePath"] for item in result["files"]] == ["brief.md"]


# --------------------------------------------------------------------------
# Downloads: exact bytes, disposition, and the open-time guarantees.
# --------------------------------------------------------------------------


def test_download_streams_exact_bytes_as_attachment(
    monkeypatch: pytest.MonkeyPatch, para_root: Path
) -> None:
    """A listed file downloads its exact bytes as an attachment with the
    guessed media type and the known size."""
    travel = _entity(para_root, "Projects", "Travel")
    _write(travel / "Files" / "Checklist.pdf", b"%PDF-1.4 real bytes\n")
    app = _app(monkeypatch, _record("files", para_root))
    with TestClient(app) as client:
        lines = _stream(client, "/api/v1/projects/travel")
        download_url = _result(lines, "files")["files"][0]["downloadUrl"]
        response = client.get(download_url)

    assert response.status_code == 200
    assert response.headers["cache-control"] == "no-store"
    assert response.headers["content-type"].startswith("application/pdf")
    assert response.headers["content-disposition"] == 'attachment; filename="Checklist.pdf"'
    assert response.headers["content-length"] == str(len(b"%PDF-1.4 real bytes\n"))
    assert response.content == b"%PDF-1.4 real bytes\n"


def test_empty_file_downloads_as_an_empty_attachment(
    monkeypatch: pytest.MonkeyPatch, para_root: Path
) -> None:
    """An empty file is a valid download: zero bytes, zero content length."""
    travel = _entity(para_root, "Projects", "Travel")
    _write(travel / "empty.txt", b"")
    app = _app(monkeypatch, _record("files", para_root))
    with TestClient(app) as client:
        lines = _stream(client, "/api/v1/projects/travel")
        download_url = _result(lines, "files")["files"][0]["downloadUrl"]
        response = client.get(download_url)

    assert response.status_code == 200
    assert response.headers["content-length"] == "0"
    assert response.content == b""


def test_removed_file_after_listing_is_not_found(
    monkeypatch: pytest.MonkeyPatch, para_root: Path
) -> None:
    """A file removed after the listing was produced: the open confirms
    absence (404), it does not fail the read."""
    travel = _entity(para_root, "Projects", "Travel")
    removed = _write(travel / "Gone.bin", b"temporary bytes\n")
    app = _app(monkeypatch, _record("files", para_root))
    with TestClient(app) as client:
        lines = _stream(client, "/api/v1/projects/travel")
        download_url = _result(lines, "files")["files"][0]["downloadUrl"]
        removed.unlink()
        problem = _problem(client, download_url)

    assert problem["status"] == 404
    assert problem["code"] == "file_not_found"
    assert problem["detail"]


def test_symlink_substituted_after_listing_fails_the_open(
    monkeypatch: pytest.MonkeyPatch, para_root: Path, tmp_path: Path
) -> None:
    """A regular file replaced by a symlink after the listing was produced:
    the open-time no-symlink enforcement fails the read (502), it does not
    serve the linked bytes nor confirm absence."""
    target = tmp_path / "target"
    _write(target / "swapped.txt", b"linked bytes\n")
    travel = _entity(para_root, "Projects", "Travel")
    swapped = _write(travel / "swapped.txt", b"original bytes\n")
    app = _app(monkeypatch, _record("files", para_root))
    with TestClient(app) as client:
        lines = _stream(client, "/api/v1/projects/travel")
        download_url = _result(lines, "files")["files"][0]["downloadUrl"]
        swapped.unlink()
        os.symlink(target / "swapped.txt", swapped)
        problem = _problem(client, download_url)

    assert problem["status"] == 502
    assert problem["code"] == "provider_read_failed"
    assert problem["detail"]


def test_directory_at_a_listed_style_path_fails_the_open(
    monkeypatch: pytest.MonkeyPatch, para_root: Path
) -> None:
    """Only regular files open: a directory sitting at the requested path
    exists, so the open fails rather than confirming absence."""
    travel = _entity(para_root, "Projects", "Travel")
    (travel / "folder").mkdir()
    app = _app(monkeypatch, _record("files", para_root))
    with TestClient(app) as client:
        url = (
            "/api/v1/projects/travel/files/files/"
            + encode_relative_path("folder")
        )
        problem = _problem(client, url)

    assert problem["status"] == 502
    assert problem["code"] == "provider_read_failed"


def test_encoded_traversal_path_is_rejected_by_the_plugin(
    monkeypatch: pytest.MonkeyPatch, para_root: Path
) -> None:
    """The reference layer decodes an encoded ``..`` segment without
    rejecting it (it is not a literal ``..``), so the plugin must reject the
    traversal itself: the open fails, never serving bytes outside the
    entity."""
    travel = _entity(para_root, "Projects", "Travel")
    _write(travel / "real.txt")
    _write(para_root.parent / "secret.txt", b"outside the entity\n")
    app = _app(monkeypatch, _record("files", para_root))
    with TestClient(app) as client:
        # ``~Li4`` is the canonical encoding of ``..``: it decodes to a
        # literal ``..`` segment, which passes the reference layer.
        problem = _problem(client, "/api/v1/projects/travel/files/files/~Li4")

    assert problem["status"] == 502
    assert problem["code"] == "provider_read_failed"

# --------------------------------------------------------------------------
# Python boundary: the activated plugin instance (never imported directly).
# --------------------------------------------------------------------------


def _activated_runtime(root: Path, record_id: str = "files") -> ProviderRuntime:
    """Activate the real File plugin through the runtime over ``root``."""
    records = parse_provider_records(json.dumps([_record(record_id, root)]))
    runtime = ProviderRuntime(records, timeout_seconds=15.0)
    asyncio.run(runtime.activate())
    return runtime


def _active(runtime: ProviderRuntime) -> ActiveProvider:
    (provider,) = runtime.select(None)
    assert isinstance(provider, ActiveProvider)
    return provider


def test_instance_reports_its_name_and_files_capability(para_root: Path) -> None:
    """The plugin identifies itself and declares the files capability only:
    Markdown bodies and task lists belong to other providers (issues #25)."""
    runtime = _activated_runtime(para_root)
    instance = _active(runtime).instance

    assert instance.source_app_name == "PARA Files"
    assert instance.capabilities == frozenset({"files"})


def test_read_note_reports_absence_even_for_existing_files(para_root: Path) -> None:
    """Notes are an unsupported content kind: every direct note read
    reports absence, even where a same-named file exists."""
    travel = _entity(para_root, "Projects", "Travel")
    _write(travel / "note.md", b"# Travel\n")
    runtime = _activated_runtime(para_root)
    instance = _active(runtime).instance

    assert asyncio.run(instance.read_note(("projects", "travel"), "note.md")) is None
    assert asyncio.run(instance.read_note(("projects", "travel"), "absent.md")) is None


@pytest.mark.parametrize(
    "relative_path",
    [
        pytest.param("", id="empty"),
        pytest.param(".", id="dot"),
        pytest.param("..", id="dotdot"),
        pytest.param("../secret.txt", id="parent-traversal"),
        pytest.param("Docs/../../secret.txt", id="nested-traversal"),
        pytest.param("a//b.txt", id="empty-segment"),
        pytest.param("/etc/passwd", id="absolute-posix"),
        pytest.param("a/./b.txt", id="dot-segment"),
        pytest.param("a/", id="trailing-slash"),
        pytest.param("/", id="root"),
    ],
)
def test_open_file_rejects_unsafe_relative_paths(
    para_root: Path, relative_path: str
) -> None:
    """The plugin enforces the path contract itself: an absolute, empty,
    dotted, or traversal path is rejected before any filesystem access."""
    runtime = _activated_runtime(para_root)
    instance = _active(runtime).instance

    with pytest.raises(ValueError):
        instance.open_file(("projects", "travel"), relative_path)


def test_open_file_confirms_absence_for_unknown_addresses(para_root: Path) -> None:
    """An unknown entity and an unknown file both confirm absence: the
    context enters and yields ``None``."""
    travel = _entity(para_root, "Projects", "Travel")
    _write(travel / "real.txt")
    runtime = _activated_runtime(para_root)
    instance = _active(runtime).instance

    async def enter(entity: tuple[str, str], relative_path: str) -> object:
        context = instance.open_file(entity, relative_path)
        return await context.__aenter__()

    assert asyncio.run(enter(("projects", "nope"), "Any/Path.bin")) is None
    assert asyncio.run(enter(("resources", "travel"), "Any/Path.bin")) is None
    assert asyncio.run(enter(("projects", "travel"), "missing.txt")) is None


def test_open_file_streams_exact_bytes(para_root: Path) -> None:
    """The download yields the file's exact bytes with its basename, the
    guessed media type, and the known size — and terminates cleanly."""
    travel = _entity(para_root, "Projects", "Travel")
    _write(travel / "Docs" / "data.pdf", b"%PDF-1.4 binary bytes\n")
    runtime = _activated_runtime(para_root)
    instance = _active(runtime).instance
    context = instance.open_file(("projects", "travel"), "Docs/data.pdf")

    async def transfer() -> tuple[str, bytes, str | None, int | None]:
        download = await context.__aenter__()
        assert download is not None
        data = bytearray()
        async for chunk in download.chunks:
            data += chunk
        await context.__aexit__(None, None, None)
        return download.filename, bytes(data), download.mime_type, download.size_bytes

    filename, payload, mime_type, size_bytes = asyncio.run(transfer())
    assert filename == "data.pdf"
    assert payload == b"%PDF-1.4 binary bytes\n"
    assert mime_type == "application/pdf"
    assert size_bytes == len(payload)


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


def test_ambiguous_entity_lookup_fails_the_read(para_root: Path) -> None:
    """A category holding two spellings that normalize onto one key makes a
    direct lookup ambiguous: the contract requires raising
    ``ProviderContractError`` instead of silently resolving to one directory.
    The plugin imports the declarations from the dashboard's public module
    ``para_dashboard.provider``, so it raises the dashboard's own class: the
    test pins the raised type by identity, the same identity the runtime
    uses to recognize a contract violation (``provider_contract_error``)."""
    _write(_entity(para_root, "Projects", "Travel") / "upper.txt")
    _write(_entity(para_root, "Projects", "travel") / "lower.txt")
    runtime = _activated_runtime(para_root)
    instance = _active(runtime).instance

    with pytest.raises(ProviderContractError):
        asyncio.run(instance.read_entity(("projects", "Travel")))

    # The download fails the same way — it must not confirm absence for a
    # file that exists in the sibling directory.
    with pytest.raises(ProviderContractError):
        context = instance.open_file(("projects", "Travel"), "lower.txt")
        asyncio.run(context.__aenter__())


def test_two_records_over_one_root_operate_independently(para_root: Path) -> None:
    """Issue #15 documents separate Provider records that may point at the
    same read-only mount: two File records over one root each enumerate and
    serve the same tree without interfering (the plugin holds no state shared
    between instances)."""
    _write(_entity(para_root, "Projects", "Travel") / "plan.md", b"the plan\n")
    records = parse_provider_records(
        json.dumps([_record("files-a", para_root), _record("files-b", para_root)])
    )
    runtime = ProviderRuntime(records, timeout_seconds=15.0)
    asyncio.run(runtime.activate())

    async def collect_reports() -> list[tuple[tuple[tuple[str, str], ...], bytes]]:
        reports = []
        for provider in runtime.select(None):
            assert isinstance(provider, ActiveProvider)
            listing = await provider.instance.list_entities()
            context = provider.instance.open_file(("projects", "travel"), "plan.md")
            download = await context.__aenter__()
            assert download is not None
            data = bytearray()
            async for chunk in download.chunks:
                data += chunk
            await context.__aexit__(None, None, None)
            reports.append((listing.entities, bytes(data)))
        return reports

    reports = asyncio.run(collect_reports())
    assert len(reports) == 2
    (first_entities, first_payload), (second_entities, second_payload) = reports
    assert first_entities == second_entities
    assert ("projects", "Travel") in first_entities
    assert first_payload == second_payload == b"the plan\n"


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
            "id": "files",
            "displayName": "Files",
            "plugin": "file",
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
        "files": sorted(item.relative_path for item in contents.files),
        "errors": [
            {"code": error.code, "section": error.section}
            for error in contents.errors
        ],
    }
    opens: dict = {}
    for relative_path in paths:
        outcome = await runtime.open_file(
            provider, ("projects", "alpha"), relative_path
        )
        entry: dict = {"status": outcome.status}
        if outcome.status == "success":
            data = bytearray()
            async for chunk in outcome.download.chunks:
                data += chunk
            entry["bytes"] = bytes(data).hex()
            entry["filename"] = outcome.download.filename
        else:
            entry["codes"] = sorted(error.code for error in outcome.errors)
        await outcome.terminate()
        opens[relative_path] = entry
    report["opens"] = opens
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
    base = Path(tempfile.mkdtemp(prefix="file-provider-perm-"))
    os.chmod(base, 0o755)
    try:
        yield base
    finally:
        shutil.rmtree(base, ignore_errors=True)


def _run_probe(base: Path, *relative_paths: str) -> dict[str, Any]:
    """Run the probe script unprivileged against ``base``; return its report."""
    script_dir = Path(tempfile.mkdtemp(prefix="file-provider-probe-"))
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
    not sink the entity — the readable files survive and the failure is
    reported as one files-section issue; the unreadable path itself fails
    its open, and a missing path confirms absence."""
    alpha = unprivileged_base / "Projects" / "alpha"
    _write(alpha / "open.txt", b"readable bytes\n")
    secret = alpha / "secret"
    _write(secret / "hidden.txt", b"hidden bytes\n")
    os.chmod(secret, 0o000)

    report = _run_probe(unprivileged_base, "open.txt", "secret/hidden.txt", "missing.txt")

    assert report["list"] == {
        "status": "success",
        "entities": ["projects/alpha"],
        "errors": [],
    }
    assert report["contents"]["status"] == "partial"
    assert report["contents"]["files"] == ["open.txt"]
    assert report["contents"]["errors"] == [
        {"code": "provider_read_failed", "section": "files"}
    ]
    assert report["opens"]["open.txt"] == {
        "status": "success",
        "bytes": b"readable bytes\n".hex(),
        "filename": "open.txt",
    }
    assert report["opens"]["secret/hidden.txt"]["status"] == "failed"
    assert report["opens"]["secret/hidden.txt"]["codes"] == ["provider_read_failed"]
    assert report["opens"]["missing.txt"]["status"] == "absent"


def test_unreadable_file_is_listed_but_fails_its_open(
    unprivileged_base: Path,
) -> None:
    """As an unprivileged user: a file the user cannot read is still a
    regular file of the entity — its metadata comes from the directory — but
    opening it fails the read instead of serving bytes or confirming
    absence."""
    alpha = unprivileged_base / "Projects" / "alpha"
    locked = _write(alpha / "locked.txt", b"locked bytes\n")
    os.chmod(locked, 0o000)
    _write(alpha / "open.txt", b"readable bytes\n")

    report = _run_probe(unprivileged_base, "locked.txt", "open.txt")

    assert report["contents"]["status"] == "success"
    assert report["contents"]["files"] == ["locked.txt", "open.txt"]
    assert report["opens"]["locked.txt"]["status"] == "failed"
    assert report["opens"]["locked.txt"]["codes"] == ["provider_read_failed"]
    assert report["opens"]["open.txt"]["status"] == "success"
    assert report["opens"]["open.txt"]["bytes"] == b"readable bytes\n".hex()


def test_fifo_at_a_listed_style_path_fails_the_open(
    unprivileged_base: Path,
) -> None:
    """A FIFO planted at a listed-style path is not a regular file: its open
    fails the read instead of confirming absence. The open is non-blocking, so
    a writer-less FIFO cannot wedge the worker thread (a blocking open would
    hang the process); the readable sibling still serves its bytes."""
    alpha = unprivileged_base / "Projects" / "alpha"
    _write(alpha / "open.txt", b"readable bytes\n")
    pipe = alpha / "pipe.bin"
    os.mkfifo(pipe)
    os.chmod(pipe, 0o644)  # the unprivileged probe must be able to open it

    report = _run_probe(unprivileged_base, "pipe.bin", "open.txt")

    assert report["opens"]["pipe.bin"]["status"] == "failed"
    assert report["opens"]["pipe.bin"]["codes"] == ["provider_read_failed"]
    assert report["opens"]["open.txt"]["status"] == "success"
    assert report["opens"]["open.txt"]["bytes"] == b"readable bytes\n".hex()
