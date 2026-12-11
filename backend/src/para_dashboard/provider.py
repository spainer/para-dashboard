"""The Python Provider contract (docs/provider-interface.md).

This module is the shared surface between dashboard plugins and the dashboard
itself. The declarations mirror the contract document exactly; change them
only by changing the document first.

Identity: :func:`normalize_entity_name` is the single normalization used for
entity-name comparison. The contract requires normalized names to be
nonempty; this function is pure and returns the empty string for blank
input, and consumers reject empty normalized names as invalid entity names.
"""

from __future__ import annotations

import re
import unicodedata
from collections.abc import AsyncIterator, Mapping
from contextlib import AbstractAsyncContextManager
from dataclasses import dataclass
from datetime import date, datetime
from typing import Literal, Protocol

#: Python entry-point group in which Provider plugins register their
#: asynchronous factory (contract: "Registration and lifecycle").
PROVIDER_ENTRY_POINT_GROUP = "para_dashboard.providers"

Category = Literal["projects", "areas", "resources", "archives"]
ContentKind = Literal["files", "notes", "tasks"]
TaskStatus = Literal["open", "completed"]
IssueKind = Literal["read_failed", "contract_error"]
EntityKey = tuple[Category, str]  # (category, entity_name)


@dataclass(frozen=True, kw_only=True)
class EntityIssue:
    entity: EntityKey
    kind: IssueKind = "read_failed"


@dataclass(frozen=True, kw_only=True)
class SectionIssue:
    section: ContentKind
    kind: IssueKind = "read_failed"


@dataclass(frozen=True, kw_only=True)
class EntityList:
    entities: tuple[EntityKey, ...] = ()
    issues: tuple[EntityIssue, ...] = ()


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
    status: TaskStatus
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


class Provider(Protocol):
    @property
    def source_app_name(self) -> str: ...

    @property
    def capabilities(self) -> frozenset[ContentKind]: ...

    async def list_entities(self) -> EntityList: ...

    async def read_entity(self, entity: EntityKey) -> EntityContents | None: ...

    async def read_note(
        self, entity: EntityKey, relative_path: str
    ) -> str | None: ...

    def open_file(
        self, entity: EntityKey, relative_path: str
    ) -> AbstractAsyncContextManager[FileDownload | None]: ...

    async def aclose(self) -> None: ...


class ProviderFactory(Protocol):
    async def __call__(
        self,
        *,
        settings: Mapping[str, object],
        credentials: Mapping[str, object],
    ) -> Provider: ...


_WHITESPACE_RUN = re.compile(r"\s+")


def normalize_entity_name(name: str) -> str:
    """Normalize an entity name for comparison (contract: "Identity and metadata").

    The order is fixed: NFC, full Unicode case folding, trim and collapse
    Unicode whitespace to single ASCII spaces, then NFC again. The result may
    be empty for blank input; the contract's requirement that normalized
    names be nonempty is enforced by consumers.
    """
    folded = unicodedata.normalize("NFC", name).casefold()
    collapsed = _WHITESPACE_RUN.sub(" ", folded).strip(" ")
    return unicodedata.normalize("NFC", collapsed)
