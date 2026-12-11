"""Python plugin-boundary tests for the Provider contract (docs/provider-interface.md).

The contract declarations are the oracle: these tests exercise the public
module surface plugin authors import and the dashboard uses to identify
entities.
"""

from __future__ import annotations

import dataclasses
from typing import get_args

import pytest

from para_dashboard.provider import (
    PROVIDER_ENTRY_POINT_GROUP,
    Category,
    ContentKind,
    EntityContents,
    EntityIssue,
    EntityKey,
    EntityList,
    File,
    FileDownload,
    IssueKind,
    Item,
    Note,
    Provider,
    ProviderContractError,
    ProviderFactory,
    SectionIssue,
    Task,
    TaskList,
    TaskStatus,
    normalize_entity_name,
)


def test_normalize_folds_case_and_trims_surrounding_whitespace() -> None:
    assert normalize_entity_name("  Travel   Planner\t\n") == "travel planner"


def test_normalize_equates_unicode_representations_and_full_case_folding() -> None:
    # Precomposed and decomposed e-acute normalize to the same name.
    assert normalize_entity_name("Café Plan") == normalize_entity_name(
        "Cafe\u0301 PLAN"
    )
    # Full Unicode case folding: sharp s folds to "ss".
    assert normalize_entity_name("STRASSE") == normalize_entity_name("straße")
    # The fi ligature case-folds to "fi".
    assert normalize_entity_name("ﬁle") == normalize_entity_name("file")


def test_normalize_collapses_unicode_whitespace_to_single_ascii_spaces() -> None:
    assert normalize_entity_name("a\u00a0\u2003b") == "a b"


def test_normalize_of_a_blank_name_is_empty() -> None:
    # The contract requires nonempty normalized names; a blank name normalizes
    # to the empty string, which callers reject as an invalid entity name.
    assert normalize_entity_name(" \t\u00a0 ") == ""


def test_entry_point_group_constant() -> None:
    assert PROVIDER_ENTRY_POINT_GROUP == "para_dashboard.providers"


def test_type_aliases_match_the_contract() -> None:
    assert get_args(Category) == ("projects", "areas", "resources", "archives")
    assert get_args(ContentKind) == ("files", "notes", "tasks")
    assert get_args(TaskStatus) == ("open", "completed")
    assert get_args(IssueKind) == ("read_failed", "contract_error")
    # EntityKey is a two-tuple of (category, entity_name).
    key: EntityKey = ("projects", "Travel")
    assert key == ("projects", "Travel")


@pytest.mark.parametrize(
    ("cls", "required", "defaults"),
    [
        (EntityIssue, {"entity"}, {"kind": "read_failed"}),
        (SectionIssue, {"section"}, {"kind": "read_failed"}),
        (EntityList, set(), {"entities": (), "issues": ()}),
        (Item, {"title", "relative_path"}, {"source_url": None, "created_at": None, "last_modified_at": None}),
        (File, {"title", "relative_path"}, {"source_url": None, "created_at": None, "last_modified_at": None, "size_bytes": None, "mime_type": None}),
        (Note, {"title", "relative_path"}, {"source_url": None, "created_at": None, "last_modified_at": None}),
        (Task, {"title", "relative_path", "status"}, {"source_url": None, "created_at": None, "last_modified_at": None, "due_date": None, "children": ()}),
        (TaskList, {"name", "tasks"}, {}),
        (EntityContents, set(), {"files": (), "notes": (), "task_lists": (), "issues": ()}),
        (FileDownload, {"filename", "chunks"}, {"mime_type": None, "size_bytes": None}),
    ],
)
def test_dataclass_shape(cls, required, defaults) -> None:
    fields = {f.name for f in dataclasses.fields(cls)}
    assert required <= fields
    for name, value in defaults.items():
        field = next(f for f in dataclasses.fields(cls) if f.name == name)
        assert field.default == value, f"{cls.__name__}.{name}"


@pytest.mark.parametrize(
    "cls",
    [EntityIssue, SectionIssue, EntityList, Item, File, Note, Task, TaskList, EntityContents, FileDownload],
)
def test_dataclasses_are_frozen_and_keyword_only(cls) -> None:
    assert cls.__dataclass_params__.frozen
    assert cls.__dataclass_params__.kw_only


def test_item_subclasses() -> None:
    assert issubclass(File, Item)
    assert issubclass(Note, Item)
    assert issubclass(Task, Item)


def test_provider_contract_error_is_an_exception() -> None:
    assert issubclass(ProviderContractError, Exception)


def test_protocols_are_structural_and_declare_the_contract_methods() -> None:
    # The protocols are the plugin authors' implementation surface; the
    # dashboard calls these members on any object satisfying them.
    assert set(Provider.__protocol_attrs__) == {
        "source_app_name",
        "capabilities",
        "list_entities",
        "read_entity",
        "read_note",
        "open_file",
        "aclose",
    }
    assert ProviderFactory.__protocol_attrs__ == {"__call__"}
