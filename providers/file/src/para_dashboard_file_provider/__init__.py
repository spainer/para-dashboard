"""Bundled File provider plugin for the PARA dashboard.

An independently packaged plugin (its own distribution, registered in the
``para_dashboard.providers`` entry-point group under the key ``file``) that
serves the regular files of a PARA folder tree (issue #24, layout per the
issue #15 resolution):

- The configured ``root`` setting is an absolute path to a real directory
  holding the four exact PARA category folders: ``Projects``, ``Areas``,
  ``Resources``, ``Archives``.
- Immediate child directories of a category folder are entities — including
  explicitly empty ones. Files directly under the root or a category folder
  are not entities.
- Every regular file below an entity is listed at its entity-relative path,
  recursively, regardless of extension; symlinks below the root are ignored
  everywhere, including links that point inside the root.
- Downloads stream the exact bytes of one exact entity-relative path as an
  attachment. The open re-enforces containment and the no-symlink rule
  component-wise (directory opens chained with ``dir_fd`` and ``O_NOFOLLOW``
  at every level), so an entry substituted after listing fails the open
  instead of escaping the tree.

Missing root, a root that is not a real directory, or a category path that
exists but is not a directory fail the read (a malformed layout establishes
nothing); a missing category folder simply contributes no entities. Within
an entity, a nested directory that cannot be read keeps its readable
siblings alive behind one files-section issue, while opening an unreadable
file fails the read.

The plugin needs no credentials; ``root`` is its only setting. A read-only
bind mount of the PARA tree is the documented deployment (README).

The contract declarations below mirror ``docs/provider-interface.md`` (the
oracle). A plugin is an independent distribution, so it carries its own copy
rather than importing the dashboard package.
"""

from __future__ import annotations

import asyncio
import mimetypes
import os
import re
import stat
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


class ProviderContractError(Exception):
    """The Provider cannot return an unambiguous, valid result."""


_WHITESPACE_RUN = re.compile(r"\s+")


def normalize_entity_name(name: str) -> str:
    """The contract's single entity-name normalization (mirrored from
    docs/provider-interface.md: NFC, case folding, whitespace collapse)."""
    folded = unicodedata.normalize("NFC", name).casefold()
    collapsed = _WHITESPACE_RUN.sub(" ", folded).strip(" ")
    return unicodedata.normalize("NFC", collapsed)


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

#: One read block of a download stream (64 KiB).
_READ_BLOCK_SIZE = 64 * 1024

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
        raise NotADirectoryError(f"file provider root is not a real directory: {root}")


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
            f"file provider: {len(matches)} directories in '{category_path}' "
            f"normalize onto the entity name '{name}'; the lookup is ambiguous"
        )
    return matches[0] if matches else None


def _validate_relative_path(relative_path: str) -> list[str]:
    """The plugin enforces the path contract itself — the reference layer
    decodes an encoded ``..`` segment without rejecting it: the path must be
    nonempty, and no segment may be empty, ``.``, or ``..``."""
    if not isinstance(relative_path, str) or relative_path == "":
        raise ValueError("file provider: relative path must be a nonempty string")
    segments = relative_path.split("/")
    if any(segment in ("", ".", "..") for segment in segments):
        raise ValueError(
            "file provider: relative path segments must not be empty, '.' or '..'"
        )
    return segments


def _scan_files(entity_dir: str) -> tuple[tuple[File, ...], bool]:
    """Every regular file below one entity directory, recursively, at its
    entity-relative POSIX path, sorted by path. Symlinks (file or directory)
    are ignored; unreadable entries and nested directories are skipped and
    reported through the ``failed`` flag (at most one files-section issue
    for the whole read)."""
    files: list[File] = []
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
                info = entry.stat(follow_symlinks=False)
            except OSError:
                failed = True
                continue
            relative = os.path.relpath(entry.path, entity_dir).replace(os.sep, "/")
            files.append(
                File(
                    title=entry.name,
                    relative_path=relative,
                    last_modified_at=datetime.fromtimestamp(
                        info.st_mtime, tz=timezone.utc
                    ),
                    size_bytes=info.st_size,
                    mime_type=mimetypes.guess_type(entry.name)[0],
                )
            )
    files.sort(key=lambda item: item.relative_path)
    return tuple(files), failed


class _FileContext:
    """The asynchronous context manager ``open_file`` returns.

    Entering it walks the entity-relative path from the entity directory
    with no-follow opens at every level (intermediate directories chained
    through ``dir_fd``), so a symlink substituted after listing fails the
    open instead of escaping the tree. ``None`` from the enter confirms
    absence (a confirmed-missing path); any other failure raises. Exiting
    releases the descriptor exactly once, no matter how the stream ended.
    """

    def __init__(self, root: str, entity: tuple[str, str], relative_path: str) -> None:
        self._root = root
        self._entity = entity
        self._segments = _validate_relative_path(relative_path)
        self._fd: int | None = None

    async def __aenter__(self) -> FileDownload | None:
        opened = await asyncio.to_thread(self._open_sync)
        if opened is None:
            return None
        fd, size_bytes, filename = opened
        self._fd = fd
        return FileDownload(
            filename=filename,
            chunks=self._chunks(fd),
            mime_type=mimetypes.guess_type(filename)[0],
            size_bytes=size_bytes,
        )

    async def __aexit__(
        self, exc_type: object, exc: object, traceback: object
    ) -> None:
        self._close()

    def _open_sync(self) -> tuple[int, int, str] | None:
        """Open the file at this context's path: ``(fd, size, filename)``,
        or ``None`` when the path is confirmed absent (``ENOENT`` at any
        level). The root and the entity are resolved exactly as the reads
        do; the final component must be a regular file."""
        _ensure_root(self._root)
        category_path = _category_dir(self._root, self._entity[0])
        if category_path is None:
            return None
        entity_dir = _resolve_entity_dir(category_path, self._entity[1])
        if entity_dir is None:
            return None
        chain: list[int] = []
        try:
            current = os.open(entity_dir, _O_DIRECTORY)
            chain.append(current)
            for segment in self._segments[:-1]:
                current = os.open(segment, _O_DIRECTORY, dir_fd=current)
                chain.append(current)
            fd = os.open(self._segments[-1], _O_FILE, dir_fd=current)
        except FileNotFoundError:
            return None  # confirmed absence: nothing at this path
        finally:
            for opened_fd in chain:
                os.close(opened_fd)
        try:
            info = os.fstat(fd)
            if not stat.S_ISREG(info.st_mode):
                raise NotADirectoryError(
                    f"file provider path is not a regular file: "
                    f"{self._entity[1]}/{self._segments[-1]}"
                )
        except BaseException:
            os.close(fd)
            raise
        return fd, info.st_size, self._segments[-1]

    async def _chunks(self, fd: int) -> AsyncIterator[bytes]:
        """The file's exact bytes in fixed blocks, off the event loop; the
        descriptor is released when the stream ends, fails, or is closed."""
        try:
            while True:
                block = await asyncio.to_thread(os.read, fd, _READ_BLOCK_SIZE)
                if not block:
                    break
                yield block
        finally:
            self._close()

    def _close(self) -> None:
        fd, self._fd = self._fd, None
        if fd is not None:
            try:
                os.close(fd)
            except OSError:
                pass


class FileProvider:
    """One File provider instance over a configured PARA root."""

    def __init__(self, root: str) -> None:
        self._root = root
        self.closed = False

    @property
    def source_app_name(self) -> str:
        return "PARA Files"

    @property
    def capabilities(self) -> frozenset[str]:
        return frozenset({"files"})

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
        files, failed = _scan_files(entity_dir)
        issues: tuple[SectionIssue, ...] = (
            (SectionIssue(section="files", kind="read_failed"),) if failed else ()
        )
        return EntityContents(files=files, issues=issues)

    async def read_note(
        self, entity: tuple[str, str], relative_path: str
    ) -> str | None:
        # Notes are an unsupported content kind: every direct read reports
        # absence (the contract: unsupported kinds report absence).
        return None

    def open_file(
        self, entity: tuple[str, str], relative_path: str
    ) -> _FileContext:
        return _FileContext(self._root, entity, relative_path)

    async def aclose(self) -> None:
        self.closed = True


async def factory(
    *, settings: dict[str, object], credentials: dict[str, object]
) -> FileProvider:
    """The registered Provider factory (contract: "Registration and lifecycle").

    ``root`` is the only setting: an absolute path to a real directory. The
    factory validates its shape only — a missing or malformed root fails
    activation; a root that later disappears fails each read, per the
    issue #15 classification.
    """
    root = settings.get("root")
    if not isinstance(root, str) or root.strip() == "" or not os.path.isabs(root):
        raise ValueError(
            "file provider: the 'root' setting must be an absolute path string"
        )
    return FileProvider(root)