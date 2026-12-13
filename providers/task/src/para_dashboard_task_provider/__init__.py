"""Test Task provider plugin for the PARA dashboard (issue #26).

An independently packaged plugin (its own distribution, registered in the
``para_dashboard.providers`` entry-point group under the key ``task``) that
simulates a non-PARA Source App — "Trip Planner" — and exercises the task
side of the Provider contract through the normal entry point:

- The Source App export is a deterministic tree of tasks. Each item either
  carries an explicit PARA mapping — an entity and a task-list name — or
  none. The mapped items land in ``Projects/travel`` (the issue #8
  resolution); unmapped items are omitted everywhere, their subtasks
  included, even a subtask that carries its own mapping.
- The mapped items are served as named task lists in order of first
  appearance, each keeping the source order of its items and subtasks, with
  independent per-task statuses, calendar due dates (including a
  deterministically overdue open task), and the optional Source App link and
  timestamps exactly where the Provider reports them.
- Task paths are synthetic: ``Tasks/<list-slug>/<task-slug>.md``, nested
  under the parent's slug. They are matched exactly and case-sensitively and
  are unique per Provider, entity, and kind — across lists and nesting
  included.
- The plugin needs no configuration and no production credentials: its
  factory rejects a record carrying settings or credentials instead of
  silently discarding them. Files and notes are unsupported content kinds:
  direct reads of them report absence.

The contract declarations are imported from the dashboard's public module
``para_dashboard.provider`` (contract: ``docs/provider-interface.md``): the
declarations exist once, shared by the dashboard and every plugin.
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from datetime import date, datetime, timezone

from para_dashboard.provider import (
    EntityContents,
    EntityList,
    FileDownload,
    Task,
    TaskList,
    TaskStatus,
    normalize_entity_name,
)

# --------------------------------------------------------------------------
# The simulated Source App export.
# --------------------------------------------------------------------------


@dataclass(frozen=True, kw_only=True)
class _Destination:
    """The explicit PARA destination of one export item: the entity it maps
    onto and the name of the task list it belongs to."""

    entity: tuple[str, str]
    task_list: str


@dataclass(frozen=True, kw_only=True)
class _SourceTask:
    """One item in the simulated Source App export.

    ``destination`` is the item's explicit PARA mapping. An item without one
    is omitted everywhere, its subtasks included — even a subtask that
    carries its own mapping goes with the unmapped parent.
    """

    title: str
    destination: _Destination | None
    status: TaskStatus
    due_date: date | None = None
    source_url: str | None = None
    created_at: datetime | None = None
    last_modified_at: datetime | None = None
    children: tuple[_SourceTask, ...] = ()


#: The one PARA destination the export maps onto (issue #8 resolution).
_TRAVEL = ("projects", "travel")
_TRIP_PLANNING = _Destination(entity=_TRAVEL, task_list="Trip Planning")
_PACKING = _Destination(entity=_TRAVEL, task_list="Packing")

#: The deterministic export. The mapped items interleave two task lists; the
#: unmapped subtree at the end is omitted everywhere.
_EXPORT: tuple[_SourceTask, ...] = (
    _SourceTask(
        title="Book flights",
        destination=_TRIP_PLANNING,
        status="open",
        # A fixed past due date on an open task: deterministically overdue
        # at any run time.
        due_date=date(2024, 3, 1),
        source_url="https://tasks.example.com/travel/book-flights",
        created_at=datetime(2024, 1, 10, 9, 0, tzinfo=timezone.utc),
        last_modified_at=datetime(2024, 2, 1, 14, 30, tzinfo=timezone.utc),
        children=(
            # Statuses are independent per task: completed children under an
            # open parent.
            _SourceTask(title="Choose airline", destination=None, status="completed"),
            _SourceTask(title="Reserve seat", destination=None, status="open"),
        ),
    ),
    _SourceTask(
        title="Reserve hotel",
        destination=_TRIP_PLANNING,
        status="open",
        due_date=date(2024, 2, 15),
        created_at=datetime(2024, 1, 12, 10, 0, tzinfo=timezone.utc),
        children=(
            _SourceTask(
                title="Confirm late check-in", destination=None, status="completed"
            ),
        ),
    ),
    _SourceTask(
        title="Plan airport transfer",
        destination=_TRIP_PLANNING,
        status="open",
        # No due date and no timestamps: the optional metadata appears only
        # where the Provider reports it.
        source_url="https://tasks.example.com/travel/airport-transfer",
    ),
    _SourceTask(
        title="Pack travel gear",
        destination=_PACKING,
        status="completed",
        # A past due date on a completed task: not an open overdue task.
        due_date=date(2024, 2, 20),
        children=(
            # Independence runs both directions: an open child under a
            # completed parent.
            _SourceTask(title="Pack rain jacket", destination=None, status="open"),
        ),
    ),
    # Unmapped source items: omitted from the enumeration and from every
    # contents read, subtasks included. "Order detergent" carries a mapping
    # of its own but is omitted with its unmapped parent.
    _SourceTask(
        title="Book grocery delivery",
        destination=None,
        status="open",
        children=(
            _SourceTask(title="Check fridge", destination=None, status="open"),
            _SourceTask(title="Order detergent", destination=_PACKING, status="open"),
        ),
    ),
)

# --------------------------------------------------------------------------
# Synthetic paths and list building.
# --------------------------------------------------------------------------

_UNSLUGGABLE = re.compile(r"[^a-z0-9]+")


def _slug(title: str) -> str:
    """A deterministic lowercase slug for one synthetic path segment."""
    return _UNSLUGGABLE.sub("-", title.lower()).strip("-")


def _to_task(
    item: _SourceTask, task_list: str, parents: tuple[str, ...] = ()
) -> Task:
    """One export item as a Task with its synthetic path: the ``Tasks`` root,
    the list slug, the task slugs down the nesting, and a ``.md`` suffix.
    Children inherit the parent's list."""
    segments = ("Tasks", _slug(task_list), *parents, _slug(item.title))
    return Task(
        title=item.title,
        relative_path="/".join(segments) + ".md",
        source_url=item.source_url,
        created_at=item.created_at,
        last_modified_at=item.last_modified_at,
        status=item.status,
        due_date=item.due_date,
        children=tuple(
            _to_task(child, task_list, (*parents, _slug(item.title)))
            for child in item.children
        ),
    )


def _build_task_lists() -> tuple[TaskList, ...]:
    """The export's mapped items as named task lists, in order of first
    appearance, each keeping the source order of its items (the contract:
    preserve the Provider order of tasks and subtasks). An unmapped item and
    its whole subtree are skipped."""
    order: list[_Destination] = []
    collected: dict[_Destination, list[Task]] = {}
    for item in _EXPORT:
        destination = item.destination
        if destination is None:
            continue
        if destination not in collected:
            collected[destination] = []
            order.append(destination)
        collected[destination].append(_to_task(item, destination.task_list))
    return tuple(
        TaskList(name=destination.task_list, tasks=tuple(collected[destination]))
        for destination in order
    )


def _is_mapped(entity: tuple[str, str]) -> bool:
    """Whether the export explicitly maps to this entity key. Names compare
    normalized (the contract's identity rule), so the decoded entity
    reference matches the mapping regardless of spelling."""
    category, name = entity
    normalized = normalize_entity_name(name)
    for item in _EXPORT:
        destination = item.destination
        if destination is None:
            continue
        mapped_category, mapped_name = destination.entity
        if (
            mapped_category == category
            and normalize_entity_name(mapped_name) == normalized
        ):
            return True
    return False


class _AbsentContext:
    """The asynchronous context manager ``open_file`` returns.

    Files are an unsupported content kind for this plugin (the contract:
    direct reads of an unsupported kind report absence): entering the context
    confirms absence by yielding ``None``. No path shape is validated: unlike
    the Markdown plugin, this plugin never consumes a path, so there is no
    path contract to enforce here."""

    async def __aenter__(self) -> FileDownload | None:
        return None

    async def __aexit__(
        self, exc_type: object, exc: object, traceback: object
    ) -> None:
        return None


class DemoTaskProvider:
    """One deterministic demo Task Provider instance over the fixed export."""

    def __init__(self) -> None:
        self.closed = False

    @property
    def source_app_name(self) -> str:
        return "Trip Planner"

    @property
    def capabilities(self) -> frozenset[str]:
        return frozenset({"tasks"})

    async def list_entities(self) -> EntityList:
        entities: list[tuple[str, str]] = []
        for item in _EXPORT:
            destination = item.destination
            if destination is None:
                continue  # unmapped items create no entities
            if destination.entity not in entities:
                entities.append(destination.entity)
        return EntityList(entities=tuple(entities))

    async def read_entity(self, entity: tuple[str, str]) -> EntityContents | None:
        if not _is_mapped(entity):
            return None  # the export maps no such entity: confirmed absence
        return EntityContents(task_lists=_build_task_lists())

    async def read_note(
        self, entity: tuple[str, str], relative_path: str
    ) -> str | None:
        # Notes are an unsupported content kind: every direct read reports
        # absence (the contract: unsupported kinds report absence).
        return None

    def open_file(
        self, entity: tuple[str, str], relative_path: str
    ) -> _AbsentContext:
        # Files are an unsupported content kind: every open reports absence.
        return _AbsentContext()

    async def aclose(self) -> None:
        self.closed = True


async def factory(
    *, settings: dict[str, object], credentials: dict[str, object]
) -> DemoTaskProvider:
    """The registered Provider factory (contract: "Registration and lifecycle").

    The plugin serves the fixed export and takes no configuration: a record
    carrying settings or credentials fails activation — isolated to the
    affected Provider — instead of silently discarding them."""
    if settings or credentials:
        raise ValueError(
            "task provider: the plugin takes no configuration; settings and "
            "credentials must both be empty"
        )
    return DemoTaskProvider()