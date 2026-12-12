# Python Provider interface

This contract is for authors of Python plugins that supply read-only data to the dashboard. It defines the types and behavior shared by plugins and the dashboard. The [OpenAPI contract](openapi.yaml) defines what REST clients see.

## Registration and lifecycle

Register an asynchronous factory in the Python entry-point group `para_dashboard.providers`. Its entry-point name is the `plugin` key in deployment configuration. Installing a plugin does not activate it: the deployment configures each Provider separately, with a stable ID, display name, plugin key, settings, and credentials. Two Providers can use the same plugin with different configuration and independent instances.

At startup, the dashboard calls the factory once per configured Provider. `settings` and `credentials` are separate, Provider-specific mappings; the dashboard passes an empty mapping for either if omitted from the deployment record. The factory validates them and returns a ready instance. If initialization fails, the factory releases resources it acquired. Missing, ambiguous, or failing registrations and failed initialization make only the affected Provider unavailable. Plugins can declare supported dashboard releases through Python package dependencies. There is no separate Provider contract version.

`source_app_name` is nonempty. `capabilities` is a nonempty set of content kinds and stays stable for the lifetime of an instance. The dashboard reuses each instance, so reads may overlap. Reads use current Source App data, honor cancellation, and must not block the event loop. The dashboard calls `aclose()` on initialized instances at shutdown.

## Public types and signatures

The following declarations describe the interface. Fields without a default are required, and dataclass fields are keyword-only. `None` in optional metadata means the value is unknown or unavailable.

```python
from __future__ import annotations

from collections.abc import AsyncIterator, Mapping
from contextlib import AbstractAsyncContextManager
from dataclasses import dataclass
from datetime import date, datetime
from typing import Literal, Protocol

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


def normalize_entity_name(name: str) -> str: ...
```

The declarations live in the dashboard's public module `para_dashboard.provider` — the single copy plugins import. A plugin declares a dependency on the dashboard package and imports the declarations from it; it never copies them. This document is the oracle: change the declarations only by changing this document first.

## Identity and metadata

- `EntityKey` is a category and an entity name. When listing entities, return the original spelling for display. For lookups, use the shared `normalize_entity_name()` on both names being compared: NFC, full Unicode case folding, trim and collapse Unicode whitespace to single ASCII spaces, then NFC again. Normalized names must be nonempty. Plain Python tuple equality does not perform this normalization. `("projects", "Travel")` and `("projects", "travel")` refer to the same entity; `("areas", "Travel")` is distinct.
- A Provider must report at most one entity per normalized key. When two reports collide, the dashboard rejects both and keeps other usable reports from that Provider. If a Provider cannot resolve a direct lookup unambiguously, it raises `ProviderContractError`.
- An item path is a nonempty, slash-delimited relative reference within an entity. It can be synthetic. Match it exactly and case-sensitively; `Flights/Ticket.pdf` and `Flights/ticket.pdf` are distinct. Paths are unique per Provider, normalized entity key, and item kind, including tasks in different lists or nested under other tasks.
- Source App links, when supplied, are absolute URIs. Timestamps are timezone-aware; due dates are calendar dates. `size_bytes` is a nonnegative byte count at most `9007199254740991`. A supplied `mime_type` is nonempty. Preserve the Provider order of tasks and subtasks. Each task has an explicit status independent of its children.
- The dashboard supplies Provider IDs and API links. Plugins do not supply REST responses or URLs for dashboard reads.

## Reads and outcomes

`list_entities()` returns the mapped entities, including explicitly empty entities. It does not retrieve item metadata or bodies. `read_entity()` resolves one key without requiring a prior listing and returns file metadata, note metadata, and task lists. It does not read file or note bodies. `read_note()` returns one note's unrendered Obsidian Markdown; `""` is a valid empty note. Unsupported content kinds have empty tuples; direct reads of an unsupported kind report absence.

An empty `EntityList()` is a successful enumeration; `EntityContents()` confirms a present, empty entity. `None` from `read_entity()`, `read_note()`, or entering the file context confirms absence. Failure to establish whether something exists is an error.

Use `EntityIssue` for a failure isolated to an entity during enumeration and `SectionIssue` for a failure isolated to files, notes, or tasks during a contents read. Include usable data from the same read, even from an affected section if only part failed. A completely read, empty supported section is also usable. A read with errors and no usable portion is a failure; it does not confirm presence or absence. Report `contract_error` for invalid or ambiguous contributions and `read_failed` for Source App read failures. If the failure cannot be scoped, raise `ProviderContractError` for a contract violation or another exception for a failed read. The dashboard translates failures into client-safe codes and messages. It does not expose exception text, settings, or credentials.

For example, `EntityContents(files=(File(title="Ticket", relative_path="Flights/Ticket.pdf"),), issues=(SectionIssue(section="tasks"),))` confirms an entity with a usable file and a task read failure. The dashboard keeps the file and reports the task issue. `None` instead confirms that the requested entity is absent.

## File downloads and timeouts

Every listed file supports a dashboard download. `open_file()` returns an asynchronous context manager for the requested entity and exact path. Entering the context opens the file and returns the download or `None` if absent. The context releases the download resources on exit, including on client disconnect, timeout, or cancellation. It also releases any acquired resources if entering the context fails.

`filename` is a nonempty download filename, independent of the item's relative path. Iterate `chunks` inside the context to read nonempty byte blocks in order. Immediate exhaustion is a valid empty file. Set the download's `size_bytes` only when the size of that exact stream is known; it is independent of any earlier metadata read. The dashboard streams the bytes as an attachment. It does not require preview or HTTP range support.

`PARA_PROVIDER_TIMEOUT_SECONDS` is the deployment setting for the Provider timeout. For entity enumeration, entity contents, and note bodies, it applies to the entire read per Provider. For downloads, it applies separately to opening the file and to waiting for each next block or end of stream from the Provider. It does not limit total download duration. A timeout is a failure, not absence. A failure before HTTP response headers are sent can be reported as an HTTP error; a failure after that aborts the transfer.
