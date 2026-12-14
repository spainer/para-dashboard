"""The integrated V1 acceptance journey (issue #28).

This module proves the unified read-only PARA experience end to end inside
the existing push checks: the real File, Markdown, and Task provider plugins
— each loaded through its own entry point exactly as a deployment loads it —
run together over **one real shared root**, with the independently installed
Task plugin mapped onto ``Projects/travel``. It is standalone HTTP acceptance:
``create_app()`` is driven through ``TestClient`` with no web frontend and no
production credentials (the File and Markdown records carry only their
``root`` setting; the Task record carries no configuration at all).

The three tests walk the journey the acceptance criteria name:

1. :func:`test_one_merged_entity_with_grouped_results_and_shared_root_overlap`
   — one merged entity across the three Providers, contents grouped by
   capability, and the shared-root overlap (the same file served as a file
   *and* as a note).
2. :func:`test_opens_the_note_downloads_the_pdf_and_orders_the_nested_tasks`
   — open the note (exact UTF-8 body), download the nested PDF (exact bytes
   as an attachment), and check the ordered nested tasks with their optional
   Source App links.
3. :func:`test_recovers_from_injected_failure_with_targeted_retry` — inject
   one recoverable Provider failure (the shared root disappears), verify the
   partial result with the successful section preserved, then recover the
   failed Providers with a targeted ``providerId`` retry.

The numbers name the tests, not the criteria: criterion 1 is the first
test, criterion 2 spans the second and third (the criterion pairs the reads
with the retry), and criterion 3 is the existing hermetic acceptance named
below.

The standalone HTTP acceptance from #8 (``test_v1_api.py`` and the route
suites) and the Provider contract acceptance from #15
(``test_provider_contract.py`` and the per-plugin suites) run in the same
push check without production credentials; this journey adds the integrated
configuration they each cover in isolation.
"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import pytest
from litestar import Litestar
from litestar.testing import TestClient

from ndjson import ndjson_lines
from para_dashboard.app import create_app

_CATEGORIES = ("Projects", "Areas", "Resources", "Archives")

# --------------------------------------------------------------------------
# The deterministic fixture data the journey reads.
# --------------------------------------------------------------------------

#: The note body the Markdown plugin serves verbatim: unrendered UTF-8
#: source, including non-ASCII characters, so the body route is proven to
#: serve the file's exact bytes rather than a lossy re-encoding.
NOTE_SOURCE = "# Travel Plan\n\nConfirm the itinerary and pack light.\n\ncafé — ünïcödé ✓\n"

#: The shared-root overlap file: a ``.md`` file the File plugin lists as a
#: file *and* the Markdown plugin lists as a note over the same root.
OVERLAP_NOTE = "# Packing\n\n- Rain jacket\n"


def _minimal_pdf(text: str) -> bytes:
    """A tiny but genuinely valid single-page PDF, built deterministically.

    Mirrors the sample Provider's builder: a catalog, a pages tree, one page,
    a content stream drawing the text, and a base-14 Helvetica font, with the
    xref offsets computed from the assembled bytes — never hard-coded — so
    the fixture PDF opens in any viewer. The builder stays a test-local copy
    instead of an import: plugins are loaded through their entry points,
    never imported by the tests, and the sample Provider's copy is private.
    """
    stream = f"BT /F1 18 Tf 72 720 Td ({text}) Tj ET".encode("ascii")
    objects = (
        b"<< /Type /Catalog /Pages 2 0 R >>",
        b"<< /Type /Pages /Kids [3 0 R] /Count 1 >>",
        b"<< /Type /Page /Parent 2 0 R /MediaBox [0 0 612 792] "
        b"/Contents 4 0 R /Resources << /Font << /F1 5 0 R >> >> >>",
        b"<< /Length " + str(len(stream)).encode("ascii") + b" >>\nstream\n"
        + stream
        + b"\nendstream",
        b"<< /Type /Font /Subtype /Type1 /BaseFont /Helvetica >>",
    )
    out = bytearray(b"%PDF-1.4\n")
    offsets: list[int] = []
    for number, body in enumerate(objects, start=1):
        offsets.append(len(out))
        out += str(number).encode("ascii") + b" 0 obj\n" + body + b"\nendobj\n"
    xref_at = len(out)
    size = len(objects) + 1
    out += b"xref\n0 " + str(size).encode("ascii") + b"\n0000000000 65535 f \n"
    for offset in offsets:
        out += f"{offset:010d} 00000 n \n".encode("ascii")
    out += (
        b"trailer\n<< /Root 1 0 R /Size " + str(size).encode("ascii")
        + b" >>\nstartxref\n" + str(xref_at).encode("ascii") + b"\n%%EOF\n"
    )
    return bytes(out)


#: The nested PDF the File plugin lists and serves (``Files/itinerary.pdf``).
PDF_BYTES = _minimal_pdf("Travel Itinerary")

# --------------------------------------------------------------------------
# Helpers (mirroring the per-plugin suites' HTTP boundary style).
# --------------------------------------------------------------------------


def _write(path: Path, content: bytes = b"content\n") -> Path:
    """Write one file, creating parent directories."""
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(content)
    return path


def _record(record_id: str, plugin: str, root: Path) -> dict[str, Any]:
    """One deployment record for the File or Markdown plugin over ``root``:
    the only configuration either plugin needs."""
    return {
        "id": record_id,
        "displayName": record_id.title(),
        "plugin": plugin,
        "settings": {"root": str(root)},
    }


def _task_record(record_id: str) -> dict[str, Any]:
    """One deployment record for the Task plugin. The record carries no
    settings or credentials: the plugin serves fixed data and needs neither."""
    return {"id": record_id, "displayName": record_id.title(), "plugin": "task"}


def _app(monkeypatch: pytest.MonkeyPatch, *records: dict[str, Any]) -> Litestar:
    """Build the app with the given deployment configuration."""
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


def _entity_pairs(result: dict[str, Any]) -> set[tuple[str, str]]:
    """The logical entity addresses a result line lists, as
    ``(category, entityRef)`` pairs."""
    return {(entity["category"], entity["entityRef"]) for entity in result["entities"]}


# --------------------------------------------------------------------------
# Fixtures: the real shared root and the integrated Provider configuration.
# --------------------------------------------------------------------------


@pytest.fixture
def shared_root(tmp_path: Path) -> Path:
    """A real shared PARA root: the four exact category folders, with the
    Travel project holding a nested PDF, Markdown notes, and a ``.md`` file
    that both the File and Markdown plugins serve over the same root (the
    shared-root overlap)."""
    root = tmp_path / "PARA"
    for category in _CATEGORIES:
        (root / category).mkdir(parents=True)
    travel = root / "Projects" / "Travel"
    (travel / "Files").mkdir(parents=True)
    (travel / "Notes").mkdir(parents=True)
    _write(travel / "Files" / "itinerary.pdf", PDF_BYTES)
    _write(travel / "Notes" / "travel-plan.md", NOTE_SOURCE.encode("utf-8"))
    _write(travel / "Notes" / "empty.md", b"")
    _write(travel / "packing.md", OVERLAP_NOTE.encode("utf-8"))
    return root


@pytest.fixture
def journey(
    monkeypatch: pytest.MonkeyPatch, shared_root: Path
) -> tuple[Litestar, Path]:
    """The integrated configuration: the File and Markdown plugins over one
    shared root, plus the independently installed Task plugin. Returns the
    app and the root (the journey renames the root to inject a failure)."""
    app = _app(
        monkeypatch,
        _record("files", "file", shared_root),
        _record("notes", "markdown", shared_root),
        _task_record("tasks"),
    )
    return app, shared_root


# --------------------------------------------------------------------------
# Criterion 1: one merged entity, grouped results, shared-root overlap.
# --------------------------------------------------------------------------


def test_one_merged_entity_with_grouped_results_and_shared_root_overlap(
    journey: tuple[Litestar, Path],
) -> None:
    """The three Plugins enumerate one logical entity — ``projects/travel`` —
    over the shared root (the File and Markdown Plugins list the ``Travel``
    directory, the Task Plugin maps onto ``travel``; all normalize to the same
    ``entityRef``). The contents read groups each Provider's contribution by
    capability, and the same file is served as a file and as a note."""
    app, _root = journey
    with TestClient(app) as client:
        entity_lines = _stream(client, "/api/v1/entities")
        contents_lines = _stream(client, "/api/v1/projects/travel")

    # One merged entity: every Provider reports exactly the one logical
    # entity, so the frontend's (category, entityRef) merge collapses the
    # three listings into a single row. The merge rule itself is observed
    # against this exact wire shape in frontend/src/merge.spec.ts.
    for provider_id in ("files", "notes", "tasks"):
        result = _result(entity_lines, provider_id)
        assert result["status"] == "success", provider_id
        assert _entity_pairs(result) == {("projects", "travel")}, provider_id
    assert entity_lines[-1] == {"type": "end", "status": "success"}

    # Grouped results: each Provider fills only its own capability's group,
    # so the contents view can render Files, Notes, and Tasks separately.
    files = _result(contents_lines, "files")
    notes = _result(contents_lines, "notes")
    tasks = _result(contents_lines, "tasks")
    assert files["status"] == notes["status"] == tasks["status"] == "success"
    assert files["files"] and not files["notes"] and not files["taskLists"]
    assert notes["notes"] and not notes["files"] and not notes["taskLists"]
    assert tasks["taskLists"] and not tasks["files"] and not tasks["notes"]
    assert contents_lines[-1] == {"type": "end", "status": "success"}

    # Shared-root overlap: over one root, the same ``.md`` file is served as
    # a file by the File plugin and as a note by the Markdown plugin; the
    # note paths are a subset of the file paths, and the PDF is a file only.
    file_paths = {item["relativePath"] for item in files["files"]}
    note_paths = {item["relativePath"] for item in notes["notes"]}
    assert note_paths <= file_paths, "every note is also served as a file"
    assert "packing.md" in file_paths and "packing.md" in note_paths
    assert "Files/itinerary.pdf" in file_paths
    assert "Files/itinerary.pdf" not in note_paths


# --------------------------------------------------------------------------
# Criterion 2: open the note, download the PDF, ordered nested tasks.
# --------------------------------------------------------------------------


def test_opens_the_note_downloads_the_pdf_and_orders_the_nested_tasks(
    journey: tuple[Litestar, Path],
) -> None:
    """Opening the note serves its exact UTF-8 source and the empty note a
    valid empty body; downloading the nested PDF serves its exact bytes as an
    attachment; and the Task plugin's lists arrive ordered and nested, with
    independent statuses, calendar due dates, and the optional Source App
    link exactly where the Provider reported it."""
    app, _root = journey
    with TestClient(app) as client:
        contents_lines = _stream(client, "/api/v1/projects/travel")
        notes = _result(contents_lines, "notes")
        files = _result(contents_lines, "files")
        tasks = _result(contents_lines, "tasks")

        plan = next(
            note
            for note in notes["notes"]
            if note["relativePath"] == "Notes/travel-plan.md"
        )
        note_response = client.get(plan["bodyUrl"])
        empty = next(
            note
            for note in notes["notes"]
            if note["relativePath"] == "Notes/empty.md"
        )
        empty_response = client.get(empty["bodyUrl"])
        pdf = next(
            item
            for item in files["files"]
            if item["relativePath"] == "Files/itinerary.pdf"
        )
        download_response = client.get(pdf["downloadUrl"])

    # Open the note: the body route serves the file's unrendered UTF-8
    # source verbatim — no lossy re-encoding.
    assert note_response.status_code == 200
    assert note_response.headers["cache-control"] == "no-store"
    assert note_response.json() == {"markdown": NOTE_SOURCE}

    # Explicit emptiness: the empty note is a valid empty body, not an
    # absence — the same distinction the contents view renders.
    assert empty_response.status_code == 200
    assert empty_response.json() == {"markdown": ""}

    # Download the PDF: the exact bytes as an attachment with the guessed
    # media type and the known size; a genuinely valid PDF, not placeholder.
    assert download_response.status_code == 200
    assert download_response.headers["content-type"].startswith("application/pdf")
    assert (
        download_response.headers["content-disposition"]
        == 'attachment; filename="itinerary.pdf"'
    )
    assert download_response.headers["content-length"] == str(len(PDF_BYTES))
    assert download_response.content == PDF_BYTES
    assert download_response.content[:5] == b"%PDF-"

    # Ordered nested tasks: the two named lists in Provider order, nested
    # subtasks in source order, independent per-task statuses, calendar due
    # dates, and the optional Source App link present and absent where the
    # Provider reported it (the Task plugin's deterministic export).
    lists = tasks["taskLists"]
    assert [task_list["name"] for task_list in lists] == ["Trip Planning", "Packing"]
    book_flights = lists[0]["tasks"][0]
    assert book_flights["title"] == "Book flights"
    assert book_flights["status"] == "open"
    assert book_flights["dueDate"] == "2024-03-01"  # a calendar due date
    assert "sourceUrl" in book_flights  # the optional Source App link, present
    assert [child["title"] for child in book_flights["children"]] == [
        "Choose airline",
        "Reserve seat",
    ]
    # The status is the Provider's own, independent of the parent's.
    assert book_flights["children"][0]["status"] == "completed"
    reserve_hotel = lists[0]["tasks"][1]
    assert reserve_hotel["title"] == "Reserve hotel"
    assert "sourceUrl" not in reserve_hotel  # the optional link, absent here


# --------------------------------------------------------------------------
# Criterion 2: recover from an injected failure with a targeted retry.
# --------------------------------------------------------------------------


def test_recovers_from_injected_failure_with_targeted_retry(
    journey: tuple[Litestar, Path],
) -> None:
    """One recoverable Provider failure — the shared root disappears, so the
    File and Markdown Plugins fail their reads while the Task Plugin (which
    holds no root) keeps succeeding — yields a partial result with the
    successful section preserved. Restoring the root and retrying only the
    failed Providers recovers them; a full re-read then succeeds."""
    app, root = journey
    hidden = root.with_name("PARA-hidden")
    with TestClient(app) as client:
        # Inject the failure: the configured root no longer exists, so the
        # File and Markdown Plugins fail each read (a read error, never an
        # absence). The Task Plugin is filesystem-independent.
        root.rename(hidden)
        try:
            failed_lines = _stream(client, "/api/v1/entities")
            failed_contents = _stream(client, "/api/v1/projects/travel")
        finally:
            hidden.rename(root)  # the failure is recoverable

        # Partial results: the two root-backed Providers failed, the Task
        # Provider still reports the merged entity — the successful section
        # is preserved through the failure.
        assert _result(failed_lines, "files")["status"] == "failed"
        assert _result(failed_lines, "notes")["status"] == "failed"
        errors = [
            *_result(failed_lines, "files")["errors"],
            *_result(failed_lines, "notes")["errors"],
        ]
        assert len(errors) == 2, "each failed Provider reports its error"
        for error in errors:
            assert error["code"] == "provider_read_failed"
        tasks_during = _result(failed_lines, "tasks")
        assert tasks_during["status"] == "success"
        assert _entity_pairs(tasks_during) == {("projects", "travel")}
        assert failed_lines[-1] == {"type": "end", "status": "partial"}

        # The contents read is partial too, and the Task Provider's task
        # lists survive — the successful section is preserved.
        assert _result(failed_contents, "files")["status"] == "failed"
        assert _result(failed_contents, "notes")["status"] == "failed"
        tasks_contents = _result(failed_contents, "tasks")
        assert tasks_contents["status"] == "success"
        assert tasks_contents["taskLists"], "the task lists survive the failure"
        assert failed_contents[-1] == {"type": "end", "status": "partial"}

        # Targeted retry: re-read only a failed Provider. The filter selects
        # exactly that Provider, and with the root restored it recovers.
        retry_files = _stream(client, "/api/v1/entities?providerId=files")
        (retry_start,) = [line for line in retry_files if line["type"] == "start"]
        assert retry_start["providers"] == [
            {"id": "files", "displayName": "Files", "sourceAppName": "PARA Files"}
        ], "the retry targets only the File Provider"
        assert _entity_pairs(_result(retry_files, "files")) == {("projects", "travel")}
        assert retry_files[-1] == {"type": "end", "status": "success"}

        retry_notes = _stream(client, "/api/v1/entities?providerId=notes")
        assert _entity_pairs(_result(retry_notes, "notes")) == {("projects", "travel")}
        assert retry_notes[-1] == {"type": "end", "status": "success"}

        # The contents view offers the same targeted retry: re-read one
        # failed Provider's contents on its own and it recovers, carrying
        # the shared-root overlap back.
        retry_contents = _stream(client, "/api/v1/projects/travel?providerId=files")
        retry_files_contents = _result(retry_contents, "files")
        assert retry_files_contents["status"] == "success"
        assert "packing.md" in {
            item["relativePath"] for item in retry_files_contents["files"]
        }
        assert retry_contents[-1] == {"type": "end", "status": "success"}

        # A full re-read now succeeds across all three Providers.
        recovered = _stream(client, "/api/v1/entities")
        for provider_id in ("files", "notes", "tasks"):
            assert _result(recovered, provider_id)["status"] == "success"
        assert recovered[-1] == {"type": "end", "status": "success"}