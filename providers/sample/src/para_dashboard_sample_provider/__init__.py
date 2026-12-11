"""Deterministic sample Provider plugin for the PARA dashboard.

An independently packaged plugin (its own distribution, registered in the
``para_dashboard.providers`` entry-point group) so it exercises the plugin
contract a real Source App plugin uses: the dashboard discovers it through
the entry point and never imports it (issue #22).

It ships no Source App connection. Every instance serves fixed, deterministic
data selected by its ``variant`` setting, which makes the dashboard's
enumeration, merging, collision, timeout, and isolation behavior reproducible
in development and tests:

- ``alpha`` / ``beta``: clean datasets that overlap on normalized entity
  names (``"Travel"``/``"travel"``, ``"Gym Membership"``/``"gym  membership"``),
  so the client-side merge has something to merge.
- ``empty``: a successful enumeration with no entities.
- ``collide``: two reports collide on one normalized key — both are rejected
  while the other reports survive.
- ``collide-mate``: reports ``collide``'s colliding key cleanly, so a test
  can show one Provider's collision does not hide another's match.
- ``issue``: one entity-level read failure alongside usable entities.
- ``slow``: enumerates and reads contents only after a long wait, to
  exercise read timeouts.
- ``broken``: the factory itself fails, to exercise activation isolation.
- ``blank-name`` / ``bad-category``: results the dashboard cannot represent,
  to exercise contract-violation handling.

Item reads are served deterministically (issue #23). Every entity a variant
knows reports fixed contents — one file, two notes, one task list — and the
documented item paths open or read from it: ``Files/Checklist.pdf`` (a full
download of a minimal but genuinely valid PDF), ``Files/Plain.bin`` and
``Files/Dossier.bin`` (downloads the contents do not list — the contract
requires listed files to be downloadable, not the reverse),
``Notes/Index.md`` (a body) and ``Notes/Empty.md`` (the valid empty body). Five further variants pin the item-read failure modes
through HTTP: ``item-absent`` (every read confirms absence), ``item-fail``
(every read fails), ``item-slow`` (every read waits past the deployment
timeout), ``item-contract`` (results the dashboard cannot use), and
``item-abort`` (a file stream that fails after its first block).

The contract declarations below mirror ``docs/provider-interface.md`` (the
oracle). A plugin is an independent distribution, so it carries its own copy
rather than importing the dashboard package.
"""

from __future__ import annotations

import asyncio
import re
import unicodedata
from collections.abc import AsyncIterator
from dataclasses import dataclass
from datetime import date, datetime, timezone

# --------------------------------------------------------------------------
# Contract declarations mirrored from docs/provider-interface.md.
# --------------------------------------------------------------------------


@dataclass(frozen=True, kw_only=True)
class EntityIssue:
    entity: tuple[str, str]  # (category, entity name)
    kind: str = "read_failed"  # "read_failed" | "contract_error"


@dataclass(frozen=True, kw_only=True)
class EntityList:
    entities: tuple[tuple[str, str], ...] = ()  # (category, entity name) pairs
    issues: tuple[EntityIssue, ...] = ()


@dataclass(frozen=True, kw_only=True)
class SectionIssue:
    section: str  # "files" | "notes" | "tasks"
    kind: str = "read_failed"


@dataclass(frozen=True, kw_only=True)
class Item:
    title: str
    relative_path: str
    source_url: str | None = None
    created_at: datetime | None = None
    last_modified_at: datetime | None = None


@dataclass(frozen=True, kw_only=True)
class File(Item):
    size_bytes: int | None = None
    mime_type: str | None = None


@dataclass(frozen=True, kw_only=True)
class Note(Item):
    pass


@dataclass(frozen=True, kw_only=True)
class Task(Item):
    status: str  # "open" | "completed"
    due_date: date | None = None
    children: tuple[Task, ...] = ()


@dataclass(frozen=True, kw_only=True)
class TaskList:
    name: str
    tasks: tuple[Task, ...]


@dataclass(frozen=True, kw_only=True)
class EntityContents:
    files: tuple[File, ...] = ()
    notes: tuple[Note, ...] = ()
    task_lists: tuple[TaskList, ...] = ()
    issues: tuple[SectionIssue, ...] = ()


@dataclass(frozen=True, kw_only=True)
class FileDownload:
    filename: str
    chunks: AsyncIterator[bytes]
    mime_type: str | None = None
    size_bytes: int | None = None


_WHITESPACE_RUN = re.compile(r"\s+")


def normalize_entity_name(name: str) -> str:
    """The contract's single entity-name normalization (mirrored from
    docs/provider-interface.md: NFC, case folding, whitespace collapse)."""
    folded = unicodedata.normalize("NFC", name).casefold()
    collapsed = _WHITESPACE_RUN.sub(" ", folded).strip(" ")
    return unicodedata.normalize("NFC", collapsed)


# --------------------------------------------------------------------------
# Deterministic datasets.
# --------------------------------------------------------------------------

_ALPHA: tuple[tuple[str, str], ...] = (
    ("projects", "Travel"),
    ("projects", "Website Redesign"),
    ("areas", "Gym Membership"),
    ("areas", "Health"),
    ("resources", "Recipe Index"),
)

_BETA: tuple[tuple[str, str], ...] = (
    ("projects", "travel"),
    ("projects", "Home Server"),
    # The doubled whitespace normalizes onto alpha's "Gym Membership".
    ("areas", "gym  membership"),
    ("resources", "Reading List"),
    ("archives", "2024 Backups"),
)

_COLLIDE: tuple[tuple[str, str], ...] = (
    ("projects", "Solo"),
    ("projects", "Twin"),
    ("projects", "twin"),  # collides with "Twin" after normalization
    ("resources", "Twin"),  # a different category: not a collision
)

# The one key "collide" collides on, reported cleanly: a Provider whose
# match must survive another Provider's collision on the same key.
_COLLIDE_MATE: tuple[tuple[str, str], ...] = (
    ("projects", "Twin"),
)

_ISSUE: tuple[tuple[str, str], ...] = (
    ("areas", "Wellness"),
    ("areas", "Budget"),
)
_ISSUE_ISSUES: tuple[EntityIssue, ...] = (
    EntityIssue(entity=("areas", "Wellness"), kind="read_failed"),
)

_BLANK_NAME: tuple[tuple[str, str], ...] = (("projects", "   "),)
_BAD_CATEGORY: tuple[tuple[str, str], ...] = (("misc", "Whatever"),)

#: variant -> (entities, issues) served by ``list_entities``.
_VARIANT_DATA: dict[str, tuple[tuple[tuple[str, str], ...], tuple[EntityIssue, ...]]] = {
    "alpha": (_ALPHA, ()),
    "beta": (_BETA, ()),
    "empty": ((), ()),
    "collide": (_COLLIDE, ()),
    "collide-mate": (_COLLIDE_MATE, ()),
    "issue": (_ISSUE, _ISSUE_ISSUES),
    "slow": (_ALPHA, ()),
    "blank-name": (_BLANK_NAME, ()),
    "bad-category": (_BAD_CATEGORY, ()),
    # Item-behavior variants: enumeration stays clean; the item reads pin
    # failure modes (see _ITEM_BEHAVIOR).
    "item-absent": ((), ()),
    "item-fail": ((), ()),
    "item-slow": ((), ()),
    "item-contract": ((), ()),
    "item-abort": ((), ()),
}

#: The variants the factory accepts. ``broken`` fails before any instance
#: exists, so it is not in the data map.
_VARIANTS = frozenset(_VARIANT_DATA) | {"broken"}

#: variant -> item-read behavior. Unlisted variants serve the deterministic
#: contents below; the listed ones fail, hang, or violate the contract on
#: purpose so HTTP tests can pin every documented outcome.
_ITEM_BEHAVIOR: dict[str, str] = {
    "item-absent": "absent",
    "item-fail": "fail",
    "item-slow": "slow",
    "item-contract": "contract",
    "item-abort": "abort",
}

# --------------------------------------------------------------------------
# Deterministic item data.
# --------------------------------------------------------------------------

def _minimal_pdf() -> bytes:
    """A tiny but genuinely valid single-page PDF, built deterministically.

    The sample Provider has no real documents, but the file it lists is a
    PDF, so the download opens in any viewer: a catalog, a pages tree, one
    page, a content stream drawing two lines of text, and a base-14
    Helvetica font. The xref offsets are computed from the assembled bytes
    — never hard-coded — so the builder stays correct if the text changes.
    """
    stream = (
        b"BT /F1 18 Tf 72 720 Td (Sample Checklist) Tj ET\n"
        b"BT /F1 11 Tf 72 696 Td "
        b"(Sample data served by the PARA dashboard - not a real document.) Tj ET"
    )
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


_CHECKLIST_BYTES = _minimal_pdf()
_PLAIN_BYTES = b"plain sample bytes\n"
_DOSSIER_BYTES = b"dossier bytes\n"

_FILE_PATH = "Files/Checklist.pdf"
_PLAIN_FILE_PATH = "Files/Plain.bin"
_DOSSIER_FILE_PATH = "Files/Dossier.bin"
_NOTE_INDEX_PATH = "Notes/Index.md"
_NOTE_EMPTY_PATH = "Notes/Empty.md"

_CREATED_AT = datetime(2024, 1, 15, 9, 30, tzinfo=timezone.utc)
_LAST_MODIFIED_AT = datetime(2024, 2, 20, 16, 45, tzinfo=timezone.utc)
_DUE_DATE = date(2024, 3, 1)


def _entity_contents(name: str) -> EntityContents:
    """The fixed contents of one known entity (``name`` is the variant's
    original display spelling)."""
    return EntityContents(
        files=(
            File(
                title=f"{name} Checklist",
                relative_path=_FILE_PATH,
                source_url="sample://files/checklist",
                created_at=_CREATED_AT,
                last_modified_at=_LAST_MODIFIED_AT,
                size_bytes=len(_CHECKLIST_BYTES),
                mime_type="application/pdf",
            ),
        ),
        notes=(
            Note(title=f"{name} Index", relative_path=_NOTE_INDEX_PATH),
            Note(title=f"{name} Empty", relative_path=_NOTE_EMPTY_PATH),
        ),
        task_lists=(
            TaskList(
                name=f"{name} Tasks",
                tasks=(
                    Task(
                        title="First step",
                        relative_path="Tasks/first-step.md",
                        status="open",
                        due_date=_DUE_DATE,
                        children=(
                            Task(
                                title="Nested detail",
                                relative_path="Tasks/nested-detail.md",
                                status="completed",
                            ),
                        ),
                    ),
                    Task(
                        title="Second step",
                        relative_path="Tasks/second-step.md",
                        status="completed",
                    ),
                ),
            ),
        ),
    )


def _note_body(name: str, relative_path: str) -> str:
    """The deterministic Markdown body of one known note."""
    return f"# {name}\n\nDeterministic sample body for {relative_path}.\n"


async def _chunk_stream(
    *blocks: bytes,
    fail_after: int | None = None,
    fail_error: BaseException | None = None,
) -> AsyncIterator[bytes]:
    """One deterministic chunk stream, optionally failing after a block."""
    for index, block in enumerate(blocks):
        yield block
        if fail_after == index and fail_error is not None:
            raise fail_error


class _SampleFileContext:
    """The asynchronous context manager ``open_file`` returns.

    It records its lifecycle so HTTP tests can prove the dashboard
    terminates the Provider's context after the response — normally, after
    an abort, or after a failed open that followed a successful enter.
    """

    def __init__(
        self,
        download: FileDownload | None,
        *,
        enter_delay: float = 0.0,
        enter_raises: bool = False,
    ) -> None:
        self._download = download
        self._enter_delay = enter_delay
        self._enter_raises = enter_raises
        self.entered = 0
        self.exited = 0

    async def __aenter__(self) -> FileDownload | None:
        self.entered += 1
        if self._enter_delay > 0:
            await asyncio.sleep(self._enter_delay)
        if self._enter_raises:
            raise RuntimeError("sample file open failed on purpose")
        return self._download

    async def __aexit__(
        self, exc_type: object, exc: object, traceback: object
    ) -> None:
        self.exited += 1


class SampleProvider:
    """One deterministic sample Provider instance."""

    def __init__(self, variant: str) -> None:
        self._variant = variant
        self.closed = False
        #: Every context ``open_file`` handed out, in order; tests inspect
        #: the enter/exit lifecycle through the deployed instance.
        self.opened_files: list[_SampleFileContext] = []

    @property
    def source_app_name(self) -> str:
        return "PARA Sample"

    @property
    def capabilities(self) -> frozenset[str]:
        return frozenset({"files", "notes", "tasks"})

    @property
    def _item_behavior(self) -> str:
        return _ITEM_BEHAVIOR.get(self._variant, "serve")

    async def list_entities(self) -> EntityList:
        if self._variant == "slow":
            # The dashboard's per-Provider read timeout cancels this wait;
            # a deployment without a timeout waits an hour on purpose.
            await asyncio.sleep(3600)
        entities, issues = _VARIANT_DATA[self._variant]
        return EntityList(entities=entities, issues=issues)

    async def read_entity(self, entity: tuple[str, str]) -> EntityContents | None:
        if self._variant == "slow":
            # The dashboard's per-Provider read timeout cancels this wait;
            # a deployment without a timeout waits an hour on purpose.
            await asyncio.sleep(3600)
        behavior = self._item_behavior
        if behavior == "absent":
            return None
        if behavior == "fail":
            raise RuntimeError("sample entity contents read failed on purpose")
        if behavior == "slow":
            await asyncio.sleep(3600)
            return None  # unreachable: the dashboard's timeout cancels the wait
        if behavior == "contract":
            # One valid file survives; the second cannot be represented
            # (an empty relative path), so the dashboard drops it with a
            # section-scoped contract error.
            return EntityContents(
                files=(
                    File(
                        title="Sample Checklist",
                        relative_path=_FILE_PATH,
                        size_bytes=len(_CHECKLIST_BYTES),
                        mime_type="application/pdf",
                    ),
                    File(title="Broken file", relative_path=""),
                ),
            )
        found = self._find_entity(entity)
        return _entity_contents(found) if found is not None else None

    async def read_note(
        self, entity: tuple[str, str], relative_path: str
    ) -> str | None:
        behavior = self._item_behavior
        if behavior == "absent":
            return None
        if behavior == "fail":
            raise RuntimeError("sample note body read failed on purpose")
        if behavior == "slow":
            await asyncio.sleep(3600)
            return None  # unreachable: the dashboard's timeout cancels the wait
        if behavior == "contract":
            # A body the contract cannot express (neither str nor None), so
            # the dashboard reports a contract error.
            return 42  # type: ignore[return-value]
        found = self._find_entity(entity)
        if found is None:
            return None
        if relative_path == _NOTE_INDEX_PATH:
            return _note_body(found, relative_path)
        if relative_path == _NOTE_EMPTY_PATH:
            return ""
        return None

    def open_file(
        self, entity: tuple[str, str], relative_path: str
    ) -> _SampleFileContext:
        behavior = self._item_behavior
        if behavior == "absent":
            context = _SampleFileContext(None)
        elif behavior == "fail":
            context = _SampleFileContext(None, enter_raises=True)
        elif behavior == "slow":
            context = _SampleFileContext(None, enter_delay=3600)
        elif behavior == "contract":
            # A download the contract cannot express (an empty filename),
            # so the dashboard fails the open after terminating the context.
            context = _SampleFileContext(
                FileDownload(filename="", chunks=_chunk_stream())
            )
        elif behavior == "abort":
            # A valid open whose stream fails after its first block, so the
            # dashboard aborts a transfer that already started.
            context = _SampleFileContext(
                FileDownload(
                    filename="broken-stream.bin",
                    chunks=_chunk_stream(
                        _CHECKLIST_BYTES[:8],
                        fail_after=0,
                        fail_error=OSError("sample stream aborted"),
                    ),
                )
            )
        else:
            context = _SampleFileContext(self._serve_download(relative_path))
        self.opened_files.append(context)
        return context

    def _serve_download(self, relative_path: str) -> FileDownload | None:
        """The deterministic download of one documented path, or ``None``
        (absence) for any other path."""
        if relative_path == _FILE_PATH:
            # The filename is independent of the item's relative path, as
            # the contract requires.
            return FileDownload(
                filename="sample-checklist.pdf",
                chunks=_chunk_stream(_CHECKLIST_BYTES),
                mime_type="application/pdf",
                size_bytes=len(_CHECKLIST_BYTES),
            )
        if relative_path == _PLAIN_FILE_PATH:
            return FileDownload(
                filename="plain-data.bin",
                chunks=_chunk_stream(_PLAIN_BYTES),
            )
        if relative_path == _DOSSIER_FILE_PATH:
            # A non-ASCII filename, so the dashboard must encode the
            # attachment disposition safely.
            return FileDownload(
                filename="dossier-café.bin",
                chunks=_chunk_stream(_DOSSIER_BYTES),
            )
        return None

    def _find_entity(self, entity: tuple[str, str]) -> str | None:
        """The variant's original display spelling for one entity key, or
        ``None`` when this variant does not know the entity."""
        category, name = entity
        normalized = normalize_entity_name(name)
        entities, _ = _VARIANT_DATA[self._variant]
        for entry_category, entry_name in entities:
            if (
                entry_category == category
                and normalize_entity_name(entry_name) == normalized
            ):
                return entry_name
        return None

    async def aclose(self) -> None:
        self.closed = True


async def factory(
    *, settings: dict[str, object], credentials: dict[str, object]
) -> SampleProvider:
    """The registered Provider factory (contract: "Registration and lifecycle").

    ``variant`` selects the deterministic dataset. ``broken`` demonstrates a
    failing activation; its error deliberately embeds the settings and
    credentials so tests can prove the dashboard never exposes them.
    """
    variant = settings.get("variant")
    if variant == "broken":
        raise RuntimeError(
            f"sample activation failed with settings={dict(settings)} "
            f"credentials={dict(credentials)}"
        )
    if not isinstance(variant, str) or variant not in _VARIANTS:
        raise ValueError(
            f"sample provider: the 'variant' setting must be one of "
            f"{sorted(_VARIANTS)}, got {variant!r}"
        )
    return SampleProvider(variant)