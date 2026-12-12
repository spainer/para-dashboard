"""Bundled Markdown provider plugin for the PARA dashboard.

An independently packaged plugin (its own distribution, registered in the
``para_dashboard.providers`` entry-point group under the key ``markdown``)
that serves the Obsidian Markdown notes of a PARA folder tree (issue #25,
layout per the issue #15 resolution):

- The configured ``root`` setting is an absolute path to a real directory
  holding the four exact PARA category folders: ``Projects``, ``Areas``,
  ``Resources``, ``Archives``.
- Immediate child directories of a category folder are entities — including
  explicitly empty ones. Files directly under the root or a category folder
  are not entities.
- Every regular file below an entity whose name ends in ``.md`` — in any
  case — is listed as a note at its entity-relative path, recursively; no
  vault markers or frontmatter are required, and empty notes are valid.
  Symlinks below the root are ignored everywhere, including links that point
  inside the root.
- Note bodies are the files' unrendered UTF-8 source, served exactly: no
  re-encoding, no substitution. The read re-enforces containment and the
  no-symlink rule component-wise (directory opens chained with ``dir_fd``
  and ``O_NOFOLLOW`` at every level), so an entry substituted after listing
  fails the read instead of escaping the tree. Invalid UTF-8 fails the read.

Missing root, a root that is not a real directory, or a category path that
exists but is not a directory fail the read (a malformed layout establishes
nothing); a missing category folder simply contributes no entities. Within
an entity, a nested directory that cannot be read keeps its readable notes
alive behind one notes-section issue, while reading an unreadable note
fails the read.

The plugin needs no credentials; ``root`` is its only setting. A read-only
bind mount of the PARA tree is the documented deployment (README).

The contract declarations are imported from the dashboard's public module
``para_dashboard.provider`` (contract: ``docs/provider-interface.md``): the
declarations exist once, and the dashboard recognizes this plugin's
``ProviderContractError`` by identity.
"""

from __future__ import annotations

import asyncio
import os
import stat
from datetime import datetime, timezone

from para_dashboard.provider import (
    EntityContents,
    EntityList,
    FileDownload,
    Note,
    ProviderContractError,
    SectionIssue,
    normalize_entity_name,
)

# --------------------------------------------------------------------------
# The PARA folder layout.
# --------------------------------------------------------------------------

#: The contract categories mapped to their exact PARA folder names under the
#: root. The mapping order fixes the enumeration order.
_CATEGORY_FOLDERS: dict[str, str] = {
    "projects": "Projects",
    "areas": "Areas",
    "resources": "Resources",
    "archives": "Archives",
}

#: One read block of a note body (64 KiB).
_READ_BLOCK_SIZE = 64 * 1024

#: The file extension that makes a regular file a note, matched case
#: insensitively (issue #25: ``.md`` in any case).
_NOTE_SUFFIX = ".md"

_O_DIRECTORY = os.O_RDONLY | getattr(os, "O_DIRECTORY", 0) | getattr(os, "O_NOFOLLOW", 0)
# O_NONBLOCK keeps a FIFO substituted at the final path from blocking the
# worker thread before the regular-file check can reject it; it has no effect
# on regular files, whose reads never block.
_O_FILE = (
    os.O_RDONLY
    | getattr(os, "O_NOFOLLOW", 0)
    | getattr(os, "O_NONBLOCK", 0)
)


def _ensure_root(root: str) -> None:
    """The root must be a real directory: a missing root, a root that is a
    symlink, or any other non-directory at the root path fails the read."""
    info = os.lstat(root)  # FileNotFoundError propagates: a read error.
    if stat.S_ISLNK(info.st_mode) or not stat.S_ISDIR(info.st_mode):
        raise NotADirectoryError(f"markdown provider root is not a real directory: {root}")


def _category_dir(root: str, category: str) -> str | None:
    """The real category directory under the root, or ``None`` when the
    category folder is missing or a symlink (both contribute nothing). A
    category path that exists but is not a directory fails the read."""
    folder = _CATEGORY_FOLDERS[category]
    path = os.path.join(root, folder)
    try:
        info = os.lstat(path)
    except FileNotFoundError:
        return None
    if stat.S_ISLNK(info.st_mode):
        return None
    if not stat.S_ISDIR(info.st_mode):
        raise NotADirectoryError(f"PARA category '{folder}' is not a directory: {path}")
    return path


def _resolve_entity_dir(category_path: str, name: str) -> str | None:
    """The real entity directory inside one category folder whose name
    normalizes onto ``name`` (the item routes pass the normalized name), or
    ``None`` when the entity does not exist. Symlinks are never entities.
    Two directories normalizing onto one key make the lookup ambiguous: the
    contract requires raising ``ProviderContractError`` rather than silently
    picking one (docs/provider-interface.md)."""
    normalized = normalize_entity_name(name)
    matches: list[str] = []
    for entry in sorted(os.scandir(category_path), key=lambda item: item.name):
        if entry.is_dir(follow_symlinks=False) and normalize_entity_name(
            entry.name
        ) == normalized:
            matches.append(entry.path)
    if len(matches) > 1:
        raise ProviderContractError(
            f"markdown provider: {len(matches)} directories in '{category_path}' "
            f"normalize onto the entity name '{name}'; the lookup is ambiguous"
        )
    return matches[0] if matches else None


def _validate_relative_path(relative_path: str) -> list[str]:
    """The plugin enforces the path contract itself — the reference layer
    decodes an encoded ``..`` segment without rejecting it: the path must be
    nonempty, and no segment may be empty, ``.``, or ``..``."""
    if not isinstance(relative_path, str) or relative_path == "":
        raise ValueError("markdown provider: relative path must be a nonempty string")
    segments = relative_path.split("/")
    if any(segment in ("", ".", "..") for segment in segments):
        raise ValueError(
            "markdown provider: relative path segments must not be empty, '.' or '..'"
        )
    return segments


def _scan_notes(entity_dir: str) -> tuple[tuple[Note, ...], bool]:
    """Every regular ``.md`` file below one entity directory, recursively,
    at its entity-relative POSIX path, sorted by path. The extension match
    is case-insensitive; symlinks (file or directory) are ignored;
    unreadable entries and nested directories are skipped and reported
    through the ``failed`` flag (at most one notes-section issue for the
    whole read)."""
    notes: list[Note] = []
    failed = False
    pending = [entity_dir]
    while pending:
        directory = pending.pop()
        try:
            entries = sorted(os.scandir(directory), key=lambda item: item.name)
        except OSError:
            failed = True
            continue
        for entry in entries:
            try:
                if entry.is_symlink():
                    continue
                if entry.is_dir(follow_symlinks=False):
                    pending.append(entry.path)
                    continue
                if not entry.is_file(follow_symlinks=False):
                    continue
                if not entry.name.lower().endswith(_NOTE_SUFFIX):
                    continue
                info = entry.stat(follow_symlinks=False)
            except OSError:
                failed = True
                continue
            relative = os.path.relpath(entry.path, entity_dir).replace(os.sep, "/")
            notes.append(
                Note(
                    title=entry.name,
                    relative_path=relative,
                    last_modified_at=datetime.fromtimestamp(
                        info.st_mtime, tz=timezone.utc
                    ),
                )
            )
    notes.sort(key=lambda item: item.relative_path)
    return tuple(notes), failed


class _AbsentContext:
    """The asynchronous context manager ``open_file`` returns.

    Files are an unsupported content kind for this plugin (contract: direct
    reads of an unsupported kind report absence). The path shape is still
    validated — the plugin enforces the path contract at every entry point
    that takes a path — and entering the context confirms absence: it
    yields ``None`` without touching the filesystem."""

    def __init__(self, relative_path: str) -> None:
        self._segments = _validate_relative_path(relative_path)

    async def __aenter__(self) -> FileDownload | None:
        return None

    async def __aexit__(
        self, exc_type: object, exc: object, traceback: object
    ) -> None:
        return None


class MarkdownProvider:
    """One Markdown provider instance over a configured PARA root."""

    def __init__(self, root: str) -> None:
        self._root = root
        self.closed = False

    @property
    def source_app_name(self) -> str:
        return "PARA Notes"

    @property
    def capabilities(self) -> frozenset[str]:
        return frozenset({"notes"})

    async def list_entities(self) -> EntityList:
        return await asyncio.to_thread(self._list_entities_sync)

    def _list_entities_sync(self) -> EntityList:
        _ensure_root(self._root)
        entities: list[tuple[str, str]] = []
        for category in _CATEGORY_FOLDERS:
            category_path = _category_dir(self._root, category)
            if category_path is None:
                continue  # a missing (or symlinked) category contributes nothing
            for entry in sorted(
                os.scandir(category_path), key=lambda item: item.name
            ):
                if entry.is_dir(follow_symlinks=False):
                    entities.append((category, entry.name))
        return EntityList(entities=tuple(entities))

    async def read_entity(self, entity: tuple[str, str]) -> EntityContents | None:
        return await asyncio.to_thread(self._read_entity_sync, entity)

    def _read_entity_sync(self, entity: tuple[str, str]) -> EntityContents | None:
        _ensure_root(self._root)
        category_path = _category_dir(self._root, entity[0])
        if category_path is None:
            return None  # a missing (or symlinked) category confirms absence
        entity_dir = _resolve_entity_dir(category_path, entity[1])
        if entity_dir is None:
            return None
        notes, failed = _scan_notes(entity_dir)
        issues: tuple[SectionIssue, ...] = (
            (SectionIssue(section="notes", kind="read_failed"),) if failed else ()
        )
        return EntityContents(notes=notes, issues=issues)

    async def read_note(
        self, entity: tuple[str, str], relative_path: str
    ) -> str | None:
        segments = _validate_relative_path(relative_path)
        return await asyncio.to_thread(self._read_note_sync, entity, segments)

    def _read_note_sync(
        self, entity: tuple[str, str], segments: list[str]
    ) -> str | None:
        """Open the note at this path with no-follow opens at every level
        (intermediate directories chained through ``dir_fd``), read its exact
        bytes, and decode them as UTF-8. ``None`` confirms absence
        (``ENOENT`` at any level); a non-regular file, an unreadable path,
        or invalid UTF-8 raises — the read fails rather than serving
        substituted bytes or confirming absence."""
        _ensure_root(self._root)
        category_path = _category_dir(self._root, entity[0])
        if category_path is None:
            return None
        entity_dir = _resolve_entity_dir(category_path, entity[1])
        if entity_dir is None:
            return None
        chain: list[int] = []
        try:
            current = os.open(entity_dir, _O_DIRECTORY)
            chain.append(current)
            for segment in segments[:-1]:
                current = os.open(segment, _O_DIRECTORY, dir_fd=current)
                chain.append(current)
            fd = os.open(segments[-1], _O_FILE, dir_fd=current)
        except FileNotFoundError:
            return None  # confirmed absence: nothing at this path
        finally:
            for opened_fd in chain:
                os.close(opened_fd)
        try:
            info = os.fstat(fd)
            if not stat.S_ISREG(info.st_mode):
                raise NotADirectoryError(
                    f"markdown provider path is not a regular file: "
                    f"{entity[1]}/{segments[-1]}"
                )
            data = bytearray()
            while True:
                block = os.read(fd, _READ_BLOCK_SIZE)
                if not block:
                    break
                data += block
        finally:
            os.close(fd)
        return data.decode("utf-8")  # invalid UTF-8 fails the read

    def open_file(
        self, entity: tuple[str, str], relative_path: str
    ) -> _AbsentContext:
        return _AbsentContext(relative_path)

    async def aclose(self) -> None:
        self.closed = True


async def factory(
    *, settings: dict[str, object], credentials: dict[str, object]
) -> MarkdownProvider:
    """The registered Provider factory (contract: "Registration and lifecycle").

    ``root`` is the only setting: an absolute path to a real directory. The
    factory validates its shape only — a missing or malformed root fails
    activation; a root that later disappears fails each read, per the
    issue #15 classification.
    """
    root = settings.get("root")
    if not isinstance(root, str) or root.strip() == "" or not os.path.isabs(root):
        raise ValueError(
            "markdown provider: the 'root' setting must be an absolute path string"
        )
    return MarkdownProvider(root)