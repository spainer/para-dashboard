"""Provider runtime tests at the module boundary (Seam B of issue #22).

These tests drive ``para_dashboard.runtime`` through its public surface only:
deployment configuration parsing, startup activation, Provider selection,
enumeration and entity-contents reads with timeout and contract validation,
and shutdown cleanup. The HTTP serialization lives in the API boundary tests
(``test_provider_streams.py``); here the same behaviors are pinned where they
are decided, without a server in between.

Pathological plugins (duplicate entry-point names, tripwire item reads) are
installed by monkeypatching the entry-point group the plugins themselves use
— ``para_dashboard.runtime.entry_points`` — because the group is the plugins'
public interface; shipping extra fixture packages would test the wrong thing.
"""

from __future__ import annotations

import asyncio
import json
import logging
from collections.abc import Callable, Mapping
from datetime import date, datetime, timezone
from typing import Any

import pytest

from para_dashboard import runtime as runtime_module
from para_dashboard.provider import (
    EntityContents,
    EntityIssue,
    EntityList,
    File,
    FileDownload,
    Note,
    ProviderContractError,
    SectionIssue,
    Task,
    TaskList,
)
from para_dashboard.runtime import (
    ContentsOutcome,
    DEFAULT_TIMEOUT_SECONDS,
    PROVIDERS_ENV_VAR,
    TIMEOUT_ENV_VAR,
    ActiveProvider,
    ProviderConfigError,
    ProviderRuntime,
    UnavailableProvider,
    parse_provider_records,
    parse_timeout_seconds,
)


def test_deployment_setting_names() -> None:
    """The deployment settings are the documented names (wayfinder #10)."""
    assert PROVIDERS_ENV_VAR == "PARA_PROVIDERS"
    assert TIMEOUT_ENV_VAR == "PARA_PROVIDER_TIMEOUT_SECONDS"

# --------------------------------------------------------------------------
# Fakes: contract-shaped instances and installable entry points.
# --------------------------------------------------------------------------


class _FakeEntryPoint:
    """An entry point stand-in: ``name`` plus a ``load()`` returning the factory."""

    def __init__(self, name: str, factory: Any) -> None:
        self.name = name
        self._factory = factory

    def load(self) -> Any:
        return self._factory


#: Sentinel: the fake was not configured to serve entity contents, so the
#: read tripwire stands (enumeration tests rely on it).
_UNSET = object()


class _FakeProvider:
    """A Provider instance whose item reads are tripwires by default.

    Enumeration must never call ``read_entity``, ``read_note``, or
    ``open_file``; if the runtime did, the tripwire exception would surface
    as a failed enumeration instead of a successful one. Configuring
    ``contents`` or ``contents_raises`` turns the ``read_entity`` tripwire
    into the configured response (``None`` included, for confirmed absence);
    the note and file tripwires stay until later slices use them.
    """

    def __init__(
        self,
        result: EntityList | None = None,
        *,
        source_app_name: str = "Fake Source",
        capabilities: frozenset[str] = frozenset({"files"}),
        delay_seconds: float = 0.0,
        raises: Exception | None = None,
        close_raises: Exception | None = None,
        contents: Any = _UNSET,
        contents_raises: Exception | None = None,
        contents_delay: float = 0.0,
        notes: Mapping[tuple[str, str], Any] = {},
        notes_raises: Mapping[tuple[str, str], Exception] = {},
        note_delay: float = 0.0,
        files: Mapping[tuple[str, str], Any] = {},
        files_raises: Mapping[tuple[str, str], Exception] = {},
        file_open_delay: float = 0.0,
        file_block_delay: float = 0.0,
        file_chunks_per_block: int = 1,
    ) -> None:
        self._result = EntityList() if result is None else result
        self._source_app_name = source_app_name
        self._capabilities = capabilities
        self._delay_seconds = delay_seconds
        self._raises = raises
        self._close_raises = close_raises
        self._contents = contents
        self._contents_raises = contents_raises
        self._contents_delay = contents_delay
        self._notes = notes
        self._notes_raises = notes_raises
        self._note_delay = note_delay
        self._files = files
        self._files_raises = files_raises
        self._file_open_delay = file_open_delay
        self._file_block_delay = file_block_delay
        self._file_chunks_per_block = file_chunks_per_block
        self.list_calls = 0
        self.read_entity_calls: list[Any] = []
        self.read_note_calls: list[tuple[Any, str]] = []
        self.open_file_calls: list[tuple[Any, str]] = []
        self.closed = False

    @property
    def source_app_name(self) -> str:
        return self._source_app_name

    @property
    def capabilities(self) -> frozenset[str]:
        return self._capabilities

    async def list_entities(self) -> EntityList:
        self.list_calls += 1
        if self._delay_seconds > 0:
            await asyncio.sleep(self._delay_seconds)
        if self._raises is not None:
            raise self._raises
        return self._result

    async def read_entity(self, entity: Any) -> Any:
        self.read_entity_calls.append(entity)
        if self._contents is _UNSET and self._contents_raises is None:
            raise AssertionError("enumeration must not read entity items")
        if self._contents_delay > 0:
            await asyncio.sleep(self._contents_delay)
        if self._contents_raises is not None:
            raise self._contents_raises
        return self._contents

    async def read_note(self, entity: Any, relative_path: str) -> Any:
        self.read_note_calls.append((entity, relative_path))
        if (entity, relative_path) not in self._notes:
            raise AssertionError("enumeration must not read notes")
        if self._note_delay > 0:
            await asyncio.sleep(self._note_delay)
        if (entity, relative_path) in self._notes_raises:
            raise self._notes_raises[(entity, relative_path)]
        return self._notes[(entity, relative_path)]

    def open_file(self, entity: Any, relative_path: str) -> Any:
        self.open_file_calls.append((entity, relative_path))
        if (entity, relative_path) not in self._files:
            raise AssertionError("enumeration must not open files")
        if self._files_raises.get((entity, relative_path)) is not None:
            raise self._files_raises[(entity, relative_path)]
        return _FakeFileDownload(
            self._files[(entity, relative_path)],
            open_delay=self._file_open_delay,
            block_delay=self._file_block_delay,
            chunks_per_block=self._file_chunks_per_block,
        )

    async def aclose(self) -> None:
        if self._close_raises is not None:
            raise self._close_raises
        self.closed = True


class _FakeFileDownload:
    """A ``FileDownload`` stand-in: an async context of async byte chunks.

    Mirrors the real context's cancellation behavior: cancelling a chunk
    wait propagates out of ``__anext__`` (as it does out of a real stream
    read). Tracks enter/exit so a test can prove the context is terminated
    even when the client disconnects mid-stream.
    """

    def __init__(
        self,
        download: FileDownload,
        *,
        open_delay: float = 0.0,
        block_delay: float = 0.0,
        chunks_per_block: int = 1,
    ) -> None:
        self._download = download
        self._open_delay = open_delay
        self._block_delay = block_delay
        self._chunks_per_block = chunks_per_block
        self._chunks: list[bytes] = []
        if download.chunk is not None:
            # Split into blocks so slow-block timeouts are testable.
            data = download.chunk
            for start in range(0, len(data), self._chunks_per_block):
                self._chunks.append(data[start : start + self._chunks_per_block])
        self.entered = 0
        self.exited = 0

    async def __aenter__(self) -> FileDownload:
        if self._open_delay > 0:
            await asyncio.sleep(self._open_delay)
        self.entered += 1
        return self._download

    async def __aexit__(self, *exc_info: object) -> None:
        self.exited += 1

    def __aiter__(self) -> "_FakeFileDownload":
        return self

    async def __anext__(self) -> bytes:
        if self._block_delay > 0:
            await asyncio.sleep(self._block_delay)
        if not self._chunks:
            raise StopAsyncIteration
        return self._chunks.pop(0)


class _RecordingFactory:
    """A factory that records each activation and keeps the instances."""

    def __init__(self, build: Callable[[], _FakeProvider] = _FakeProvider) -> None:
        self._build = build
        self.calls: list[tuple[Mapping[str, object], Mapping[str, object]]] = []
        self.instances: list[_FakeProvider] = []

    async def __call__(
        self, *, settings: Mapping[str, object], credentials: Mapping[str, object]
    ) -> _FakeProvider:
        self.calls.append((settings, credentials))
        instance = self._build()
        self.instances.append(instance)
        return instance


def _install(monkeypatch: pytest.MonkeyPatch, *entry_points: _FakeEntryPoint) -> None:
    """Replace the plugin entry-point group with the given fakes."""
    monkeypatch.setattr(
        runtime_module, "entry_points", lambda group: list(entry_points)
    )


def _records_json(*records: dict[str, Any]) -> str:
    return json.dumps(list(records))


def _record(record_id: str = "alpha", **extra: Any) -> dict[str, Any]:
    record: dict[str, Any] = {
        "id": record_id,
        "displayName": record_id.title(),
        "plugin": "sample",
    }
    record.update(extra)
    return record


def _activated(
    monkeypatch: pytest.MonkeyPatch,
    records_json: str,
    *entry_points: _FakeEntryPoint,
    timeout_seconds: float = 15.0,
) -> ProviderRuntime:
    """Parse, build, and activate a runtime over fake plugins."""
    _install(monkeypatch, *entry_points)
    runtime = ProviderRuntime(
        parse_provider_records(records_json), timeout_seconds=timeout_seconds
    )
    asyncio.run(runtime.activate())
    return runtime


def _outcome_entities(outcome: Any) -> list[tuple[str, str, str]]:
    """(category, display name, normalized name) per surviving entity."""
    return [
        (entity.category, entity.name, entity.normalized_name)
        for entity in outcome.entities
    ]


# --------------------------------------------------------------------------
# Deployment configuration parsing.
# --------------------------------------------------------------------------


def test_unset_configuration_configures_no_providers() -> None:
    assert parse_provider_records(None) == ()
    assert parse_provider_records("[]") == ()


def test_full_record_parses_settings_and_credentials() -> None:
    raw = _records_json(
        _record(
            "alpha",
            settings={"variant": "alpha"},
            credentials={"token": "t"},
        )
    )
    (record,) = parse_provider_records(raw)
    assert record.id == "alpha"
    assert record.display_name == "Alpha"
    assert record.plugin == "sample"
    assert record.settings == {"variant": "alpha"}
    assert record.credentials == {"token": "t"}


def test_omitted_settings_and_credentials_are_empty_mappings() -> None:
    (record,) = parse_provider_records(_records_json(_record()))
    assert record.settings == {}
    assert record.credentials == {}


def test_configuration_keeps_record_order() -> None:
    raw = _records_json(_record("beta"), _record("alpha"), _record("gamma"))
    assert [record.id for record in parse_provider_records(raw)] == [
        "beta",
        "alpha",
        "gamma",
    ]


@pytest.mark.parametrize(
    "raw",
    [
        "",  # not valid JSON
        "not json",
        "{}",  # not an array
        '"alpha"',
        "null",
        "5",
    ],
)
def test_malformed_deployment_configuration_fails_startup(raw: str) -> None:
    with pytest.raises(ProviderConfigError):
        parse_provider_records(raw)


@pytest.mark.parametrize(
    "record",
    [
        {"displayName": "Alpha", "plugin": "sample"},  # missing id
        {"id": "alpha", "plugin": "sample"},  # missing displayName
        {"id": "alpha", "displayName": "Alpha"},  # missing plugin
        {"id": "", "displayName": "Alpha", "plugin": "sample"},  # blank id
        {"id": "   ", "displayName": "Alpha", "plugin": "sample"},
        {"id": "alpha", "displayName": "", "plugin": "sample"},
        {"id": "alpha", "displayName": "Alpha", "plugin": "  "},
        {"id": 5, "displayName": "Alpha", "plugin": "sample"},  # non-string
        {"id": "alpha", "displayName": None, "plugin": "sample"},
        {
            "id": "alpha",
            "displayName": "Alpha",
            "plugin": "sample",
            "settings": [],  # not an object
        },
        {
            "id": "alpha",
            "displayName": "Alpha",
            "plugin": "sample",
            "credentials": None,  # not an object
        },
        {
            "id": "alpha",
            "displayName": "Alpha",
            "plugin": "sample",
            "extra": 1,  # unknown field
        },
    ],
)
def test_invalid_record_fails_startup(record: dict[str, Any]) -> None:
    with pytest.raises(ProviderConfigError):
        parse_provider_records(_records_json(record))


def test_duplicate_provider_id_fails_startup() -> None:
    raw = _records_json(_record("alpha"), _record("alpha", plugin="other"))
    with pytest.raises(ProviderConfigError, match="record 2"):
        parse_provider_records(raw)


def test_configuration_errors_never_quote_configured_values() -> None:
    """Error messages name fields and positions, never configured values —
    credentials must not leak into startup failures (logs included)."""
    secret = "sup3r-secret-token"
    cases = [
        # truncated JSON: the parse error must not carry the fragment
        '{"id": "alpha", "credentials": {"token": "' + secret,
        # unknown field: the key name may appear, the value may not
        _records_json(
            {
                "id": "alpha",
                "displayName": "Alpha",
                "plugin": "sample",
                "credentiazls": {"token": secret},
            }
        ),
        # non-object settings: same rule
        _records_json(
            _record("alpha", settings={"token": secret}) | {"settings": [secret]}
        ),
    ]
    for raw in cases:
        with pytest.raises(ProviderConfigError) as excinfo:
            parse_provider_records(raw)
        assert secret not in str(excinfo.value)


# --------------------------------------------------------------------------
# Timeout setting parsing.
# --------------------------------------------------------------------------


def test_timeout_defaults_to_fifteen_seconds() -> None:
    assert DEFAULT_TIMEOUT_SECONDS == 15.0
    assert parse_timeout_seconds(None) == DEFAULT_TIMEOUT_SECONDS


@pytest.mark.parametrize(
    ("raw", "expected"),
    [("30", 30.0), ("0.25", 0.25), ("1e2", 100.0)],
)
def test_explicit_timeout_is_parsed(raw: str, expected: float) -> None:
    assert parse_timeout_seconds(raw) == expected


@pytest.mark.parametrize("raw", ["", "0", "-1", "abc", "nan", "inf", "1e999"])
def test_invalid_timeout_fails_startup(raw: str) -> None:
    with pytest.raises(ProviderConfigError):
        parse_timeout_seconds(raw)


# --------------------------------------------------------------------------
# Startup activation: once per record, independent instances, isolation.
# --------------------------------------------------------------------------


def test_activation_builds_instances_at_startup_not_on_first_read(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    factory = _RecordingFactory()
    _install(monkeypatch, _FakeEntryPoint("sample", factory))
    runtime = ProviderRuntime(parse_provider_records(_records_json(_record())))
    assert runtime.select(None) == ()  # nothing before activation

    asyncio.run(runtime.activate())

    (provider,) = runtime.select(None)
    assert isinstance(provider, ActiveProvider)
    assert provider.instance is factory.instances[0]
    assert factory.instances[0].list_calls == 0  # activated, not yet read


def test_factory_is_called_once_per_record_with_separate_mappings(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    factory = _RecordingFactory()
    runtime = _activated(
        monkeypatch,
        _records_json(
            _record("alpha", settings={"variant": "alpha"}, credentials={"token": "t"})
        ),
        _FakeEntryPoint("sample", factory),
    )
    assert len(factory.calls) == 1
    settings, credentials = factory.calls[0]
    assert settings == {"variant": "alpha"}
    assert credentials == {"token": "t"}
    assert settings is not credentials
    assert isinstance(runtime.select(None)[0], ActiveProvider)


def test_two_records_one_plugin_get_independent_instances(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    factory = _RecordingFactory()
    runtime = _activated(
        monkeypatch,
        _records_json(_record("alpha"), _record("beta")),
        _FakeEntryPoint("sample", factory),
    )
    assert len(factory.calls) == 2
    first, second = factory.instances
    assert first is not second
    selection = runtime.select(None)
    assert selection[0].instance is first
    assert selection[1].instance is second


def test_missing_plugin_makes_only_that_provider_unavailable(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    factory = _RecordingFactory()
    runtime = _activated(
        monkeypatch,
        _records_json(_record("alpha", plugin="absent"), _record("beta")),
        _FakeEntryPoint("sample", factory),
    )
    alpha, beta = runtime.select(None)
    assert isinstance(alpha, UnavailableProvider)
    assert alpha.record.id == "alpha"
    assert isinstance(beta, ActiveProvider)
    assert len(factory.calls) == 1  # only the registered plugin activated


def test_ambiguous_plugin_registration_makes_the_provider_unavailable(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    first = _RecordingFactory()
    second = _RecordingFactory()
    runtime = _activated(
        monkeypatch,
        _records_json(_record()),
        _FakeEntryPoint("sample", first),
        _FakeEntryPoint("sample", second),
    )
    (provider,) = runtime.select(None)
    assert isinstance(provider, UnavailableProvider)
    assert first.calls == [] and second.calls == []  # neither factory ran


def test_failing_factory_makes_only_that_provider_unavailable(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    async def broken_factory(
        *, settings: Mapping[str, object], credentials: Mapping[str, object]
    ) -> Any:
        raise RuntimeError("activation exploded")

    good = _RecordingFactory()
    _install(
        monkeypatch,
        _FakeEntryPoint("sample", broken_factory),
        _FakeEntryPoint("other", good),
    )
    runtime = ProviderRuntime(
        parse_provider_records(
            _records_json(
                _record("alpha", plugin="sample"), _record("beta", plugin="other")
            )
        )
    )
    asyncio.run(runtime.activate())
    alpha, beta = runtime.select(None)
    assert isinstance(alpha, UnavailableProvider)
    assert isinstance(beta, ActiveProvider)


def test_sync_factory_is_a_failed_activation(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A factory that forgets to be asynchronous cannot produce an instance."""

    def sync_factory(*, settings: Mapping[str, object], credentials: Mapping[str, object]) -> Any:
        return _FakeProvider()

    runtime = _activated(
        monkeypatch, _records_json(_record()), _FakeEntryPoint("sample", sync_factory)
    )
    (provider,) = runtime.select(None)
    assert isinstance(provider, UnavailableProvider)


def test_instance_violating_basic_metadata_is_unavailable(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    for kwargs in (
        {"source_app_name": ""},  # contract: nonempty
        {"capabilities": frozenset()},  # contract: nonempty
    ):
        factory = _RecordingFactory(build=lambda kwargs=kwargs: _FakeProvider(**kwargs))
        runtime = _activated(
            monkeypatch, _records_json(_record()), _FakeEntryPoint("sample", factory)
        )
        (provider,) = runtime.select(None)
        assert isinstance(provider, UnavailableProvider), kwargs


def test_factory_returning_nothing_is_unavailable(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    async def empty_factory(
        *, settings: Mapping[str, object], credentials: Mapping[str, object]
    ) -> Any:
        return None

    runtime = _activated(
        monkeypatch, _records_json(_record()), _FakeEntryPoint("sample", empty_factory)
    )
    (provider,) = runtime.select(None)
    assert isinstance(provider, UnavailableProvider)


# --------------------------------------------------------------------------
# Selection and lookup.
# --------------------------------------------------------------------------


def test_select_without_filter_returns_every_record_in_config_order(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    runtime = _activated(
        monkeypatch,
        _records_json(_record("alpha"), _record("beta", plugin="absent")),
        _FakeEntryPoint("sample", _RecordingFactory()),
    )
    selection = runtime.select(None)
    assert [provider.record.id for provider in selection] == ["alpha", "beta"]
    assert isinstance(selection[0], ActiveProvider)
    assert isinstance(selection[1], UnavailableProvider)


def test_select_with_filter_returns_the_one_matching_record(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    runtime = _activated(
        monkeypatch,
        _records_json(_record("alpha"), _record("beta")),
        _FakeEntryPoint("sample", _RecordingFactory()),
    )
    (selected,) = runtime.select("beta")
    assert selected.record.id == "beta"
    assert runtime.select("nope") == ()


def test_find_resolves_configured_provider_ids(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    runtime = _activated(
        monkeypatch,
        _records_json(_record("alpha"), _record("beta", plugin="absent")),
        _FakeEntryPoint("sample", _RecordingFactory()),
    )
    assert runtime.find("alpha") is not None
    assert runtime.find("beta") is not None  # configured even when unavailable
    assert runtime.find("gamma") is None


# --------------------------------------------------------------------------
# Enumeration: success, timeout, failures, validation, collisions.
# --------------------------------------------------------------------------


def _single(monkeypatch: pytest.MonkeyPatch, provider: _FakeProvider) -> ProviderRuntime:
    """A runtime with one active Provider serving the given instance."""
    factory = _RecordingFactory(build=lambda: provider)
    return _activated(
        monkeypatch, _records_json(_record()), _FakeEntryPoint("sample", factory)
    )


def test_successful_enumeration_normalizes_names_but_keeps_display_spelling(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    result = EntityList(
        entities=(("projects", "Travel"), ("areas", "Gym   Membership"))
    )
    runtime = _single(monkeypatch, _FakeProvider(result))
    outcome = asyncio.run(runtime.list_entities(runtime.select(None)[0]))

    assert outcome.provider_id == "alpha"
    assert outcome.status == "success"
    assert outcome.errors == ()
    assert _outcome_entities(outcome) == [
        ("projects", "Travel", "travel"),
        ("areas", "Gym   Membership", "gym membership"),
    ]


def test_empty_enumeration_is_a_successful_read(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    runtime = _single(monkeypatch, _FakeProvider(EntityList()))
    outcome = asyncio.run(runtime.list_entities(runtime.select(None)[0]))

    assert outcome.status == "success"
    assert outcome.entities == ()
    assert outcome.errors == ()


def test_enumeration_never_reads_items(monkeypatch: pytest.MonkeyPatch) -> None:
    """The tripwire fakes fail any item read; a success proves none ran."""
    runtime = _single(monkeypatch, _FakeProvider(EntityList(entities=(("areas", "X"),))))
    outcome = asyncio.run(runtime.list_entities(runtime.select(None)[0]))
    assert outcome.status == "success"


def test_slow_provider_times_out_as_a_failure(monkeypatch: pytest.MonkeyPatch) -> None:
    runtime = _activated(
        monkeypatch,
        _records_json(_record()),
        _FakeEntryPoint("sample", _RecordingFactory(build=lambda: _FakeProvider(delay_seconds=30))),
        timeout_seconds=0.05,
    )
    outcome = asyncio.run(runtime.list_entities(runtime.select(None)[0]))

    assert outcome.status == "failed"
    assert outcome.entities == ()
    assert len(outcome.errors) == 1
    assert outcome.errors[0].code == "provider_timeout"
    assert outcome.errors[0].entity is None


def test_timeout_is_per_provider(monkeypatch: pytest.MonkeyPatch) -> None:
    slow = _FakeProvider(delay_seconds=30)
    fast = _FakeProvider(EntityList(entities=(("areas", "Quick"),)))
    runtime = _activated(
        monkeypatch,
        _records_json(_record("alpha"), _record("beta", plugin="quick")),
        _FakeEntryPoint("sample", _RecordingFactory(build=lambda: slow)),
        _FakeEntryPoint("quick", _RecordingFactory(build=lambda: fast)),
        timeout_seconds=0.05,
    )
    alpha, beta = runtime.select(None)
    first = asyncio.run(runtime.list_entities(alpha))
    second = asyncio.run(runtime.list_entities(beta))

    assert first.status == "failed"
    assert first.errors[0].code == "provider_timeout"
    assert second.status == "success"
    assert _outcome_entities(second) == [("areas", "Quick", "quick")]


def test_provider_contract_error_exception_fails_the_read(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    runtime = _single(
        monkeypatch, _FakeProvider(raises=ProviderContractError("ambiguous entity"))
    )
    outcome = asyncio.run(runtime.list_entities(runtime.select(None)[0]))

    assert outcome.status == "failed"
    assert outcome.errors[0].code == "provider_contract_error"


def test_other_exception_fails_the_read_without_leaking_its_text(
    monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
) -> None:
    runtime = _single(
        monkeypatch, _FakeProvider(raises=RuntimeError("api_key=abc123 is down"))
    )
    with caplog.at_level(logging.WARNING):
        outcome = asyncio.run(runtime.list_entities(runtime.select(None)[0]))

    assert outcome.status == "failed"
    assert len(outcome.errors) == 1
    assert outcome.errors[0].code == "provider_read_failed"
    assert "abc123" not in outcome.errors[0].message
    assert outcome.errors[0].message != ""
    # The log names the Provider and the failure class, never the exception
    # text, which may embed settings or credentials.
    assert "abc123" not in caplog.text
    assert "RuntimeError" in caplog.text
    assert "alpha" in caplog.text


def test_unavailable_provider_reports_unavailable_without_an_instance(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    runtime = _activated(
        monkeypatch, _records_json(_record(plugin="absent"))
    )
    (provider,) = runtime.select(None)
    outcome = asyncio.run(runtime.list_entities(provider))

    assert outcome.status == "failed"
    assert outcome.entities == ()
    assert outcome.errors[0].code == "provider_unavailable"
    assert outcome.errors[0].message != ""


def test_activation_failure_text_never_reaches_outcomes(
    monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
) -> None:
    async def broken_factory(
        *, settings: Mapping[str, object], credentials: Mapping[str, object]
    ) -> Any:
        raise RuntimeError(f"token {credentials['token']} refused")

    with caplog.at_level(logging.WARNING):
        runtime = _activated(
            monkeypatch,
            _records_json(_record(credentials={"token": "sup3r-secret"})),
            _FakeEntryPoint("sample", broken_factory),
        )
        (provider,) = runtime.select(None)
        outcome = asyncio.run(runtime.list_entities(provider))

    assert outcome.errors[0].code == "provider_unavailable"
    assert "sup3r-secret" not in outcome.errors[0].message
    # The activation log names the Provider and the failure class, never
    # the exception text, which embeds the configured credential.
    assert "sup3r-secret" not in caplog.text
    assert "RuntimeError" in caplog.text


def test_colliding_reports_are_rejected_and_other_reports_survive(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    result = EntityList(
        entities=(
            ("projects", "Solo"),
            ("projects", "Twin"),
            ("projects", "twin"),  # collides with "Twin" after normalization
            ("resources", "Twin"),  # different category: not a collision
        )
    )
    runtime = _single(monkeypatch, _FakeProvider(result))
    outcome = asyncio.run(runtime.list_entities(runtime.select(None)[0]))

    assert outcome.status == "partial"
    assert _outcome_entities(outcome) == [
        ("projects", "Solo", "solo"),
        ("resources", "Twin", "twin"),
    ]
    assert len(outcome.errors) == 1
    error = outcome.errors[0]
    assert error.code == "provider_contract_error"
    assert error.entity == ("projects", "twin")
    assert error.message != ""


def test_blank_normalized_name_fails_the_whole_read(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """An entity the dashboard cannot address cannot be scoped to an error."""
    runtime = _single(monkeypatch, _FakeProvider(EntityList(entities=(("projects", "   "),))))
    outcome = asyncio.run(runtime.list_entities(runtime.select(None)[0]))

    assert outcome.status == "failed"
    assert outcome.entities == ()
    assert outcome.errors[0].code == "provider_contract_error"
    assert outcome.errors[0].entity is None


def test_unknown_category_fails_the_whole_read(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    runtime = _single(monkeypatch, _FakeProvider(EntityList(entities=(("misc", "Thing"),))))
    outcome = asyncio.run(runtime.list_entities(runtime.select(None)[0]))

    assert outcome.status == "failed"
    assert outcome.errors[0].code == "provider_contract_error"


def test_malformed_result_fails_the_whole_read(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    runtime = _single(monkeypatch, _FakeProvider(result="not an EntityList"))
    outcome = asyncio.run(runtime.list_entities(runtime.select(None)[0]))

    assert outcome.status == "failed"
    assert outcome.errors[0].code == "provider_contract_error"


def test_scoped_issue_keeps_the_entity_and_reports_a_safe_error(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    result = EntityList(
        entities=(("areas", "Wellness"), ("areas", "Budget")),
        issues=(EntityIssue(entity=("areas", "Wellness"), kind="read_failed"),),
    )
    runtime = _single(monkeypatch, _FakeProvider(result))
    outcome = asyncio.run(runtime.list_entities(runtime.select(None)[0]))

    assert outcome.status == "partial"
    assert _outcome_entities(outcome) == [
        ("areas", "Wellness", "wellness"),
        ("areas", "Budget", "budget"),
    ]
    assert len(outcome.errors) == 1
    error = outcome.errors[0]
    assert error.code == "provider_read_failed"
    assert error.entity == ("areas", "wellness")  # normalized identity


def test_contract_error_issue_uses_the_contract_error_code(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    result = EntityList(
        entities=(("areas", "Wellness"),),
        issues=(EntityIssue(entity=("areas", "Wellness"), kind="contract_error"),),
    )
    runtime = _single(monkeypatch, _FakeProvider(result))
    outcome = asyncio.run(runtime.list_entities(runtime.select(None)[0]))

    assert outcome.status == "partial"
    assert outcome.errors[0].code == "provider_contract_error"


def test_issue_without_any_usable_entity_is_a_failed_read(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    result = EntityList(issues=(EntityIssue(entity=("areas", "X"), kind="read_failed"),))
    runtime = _single(monkeypatch, _FakeProvider(result))
    outcome = asyncio.run(runtime.list_entities(runtime.select(None)[0]))

    assert outcome.status == "failed"
    assert outcome.entities == ()
    assert len(outcome.errors) == 1


def test_issue_with_an_unaddressable_entity_fails_the_whole_read(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    result = EntityList(
        entities=(("areas", "Wellness"),),
        issues=(EntityIssue(entity=("areas", "   "), kind="read_failed"),),
    )
    runtime = _single(monkeypatch, _FakeProvider(result))
    outcome = asyncio.run(runtime.list_entities(runtime.select(None)[0]))

    assert outcome.status == "failed"
    assert outcome.errors[0].code == "provider_contract_error"


# --------------------------------------------------------------------------
# Entity contents: absence, presence, scoped issues, item validation.
# --------------------------------------------------------------------------


def _read(
    monkeypatch: pytest.MonkeyPatch, provider: _FakeProvider
) -> ContentsOutcome:
    """One contents read of ``("projects", "travel")`` on a one-Provider runtime."""
    runtime = _single(monkeypatch, provider)
    return asyncio.run(
        runtime.read_entity(runtime.select(None)[0], ("projects", "travel"))
    )


def test_contents_none_confirms_absence(monkeypatch: pytest.MonkeyPatch) -> None:
    provider = _FakeProvider(contents=None)
    outcome = _read(monkeypatch, provider)

    assert isinstance(outcome, ContentsOutcome)
    assert outcome.status == "absent"
    assert outcome.files == () and outcome.notes == () and outcome.task_lists == ()
    assert outcome.errors == ()
    # The key passes through untouched; the Provider resolves it itself.
    assert provider.read_entity_calls == [("projects", "travel")]


def test_empty_contents_confirms_a_present_empty_entity(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    outcome = _read(monkeypatch, _FakeProvider(contents=EntityContents()))

    assert outcome.status == "success"
    assert outcome.files == () and outcome.notes == () and outcome.task_lists == ()
    assert outcome.errors == ()


def test_contents_success_keeps_validated_items_in_provider_order(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    created = datetime(2026, 1, 2, 3, 4, 5, tzinfo=timezone.utc)
    modified = datetime(2026, 2, 3, 4, 5, 6, tzinfo=timezone.utc)
    contents = EntityContents(
        files=(
            File(
                title="Ticket",
                relative_path="Flights/Ticket.pdf",
                source_url="obsidian://vault/Flights/Ticket.pdf",
                created_at=created,
                last_modified_at=modified,
                size_bytes=2048,
                mime_type="application/pdf",
            ),
        ),
        notes=(
            Note(
                title="Planner",
                relative_path="Planner.md",
                source_url="https://app.example/notes/Planner.md",
                created_at=created,
            ),
        ),
        task_lists=(
            TaskList(
                name="Trip prep",
                tasks=(
                    Task(
                        title="Book hotel",
                        relative_path="Trip prep/Book hotel.md",
                        status="open",
                        due_date=date(2026, 3, 1),
                        children=(
                            Task(
                                title="Compare prices",
                                relative_path="Trip prep/Book hotel/Compare prices.md",
                                status="completed",
                            ),
                        ),
                    ),
                    Task(
                        title="Pack bags",
                        relative_path="Trip prep/Pack bags.md",
                        status="open",
                    ),
                ),
            ),
        ),
    )
    outcome = _read(monkeypatch, _FakeProvider(contents=contents))

    assert outcome.status == "success"
    assert outcome.errors == ()
    (ticket,) = outcome.files
    assert isinstance(ticket, File)
    assert ticket.title == "Ticket"
    assert ticket.relative_path == "Flights/Ticket.pdf"
    assert ticket.source_url == "obsidian://vault/Flights/Ticket.pdf"
    assert ticket.created_at == created
    assert ticket.last_modified_at == modified
    assert ticket.size_bytes == 2048
    assert ticket.mime_type == "application/pdf"
    (planner,) = outcome.notes
    assert isinstance(planner, Note)
    assert planner.title == "Planner"
    assert planner.relative_path == "Planner.md"
    (trip,) = outcome.task_lists
    assert isinstance(trip, TaskList)
    assert trip.name == "Trip prep"
    assert [task.title for task in trip.tasks] == ["Book hotel", "Pack bags"]
    booking = trip.tasks[0]
    assert isinstance(booking, Task)
    assert booking.status == "open"
    assert booking.due_date == date(2026, 3, 1)
    (child,) = booking.children
    assert child.status == "completed"
    assert child.due_date is None


def test_scoped_issue_keeps_usable_data_and_reports_a_section_error(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """The contract's example: a usable file plus a task-read failure."""
    contents = EntityContents(
        files=(File(title="Ticket", relative_path="Flights/Ticket.pdf"),),
        issues=(SectionIssue(section="tasks"),),
    )
    outcome = _read(monkeypatch, _FakeProvider(contents=contents))

    assert outcome.status == "partial"
    assert [file.title for file in outcome.files] == ["Ticket"]
    assert outcome.notes == () and outcome.task_lists == ()
    assert len(outcome.errors) == 1
    error = outcome.errors[0]
    assert error.code == "provider_read_failed"
    assert error.section == "tasks"
    assert error.message != ""


@pytest.mark.parametrize(
    ("kind", "code"),
    [("read_failed", "provider_read_failed"), ("contract_error", "provider_contract_error")],
)
def test_section_issue_kind_maps_to_a_client_safe_code(
    monkeypatch: pytest.MonkeyPatch, kind: str, code: str
) -> None:
    contents = EntityContents(
        files=(File(title="Ticket", relative_path="Flights/Ticket.pdf"),),
        issues=(SectionIssue(section="tasks", kind=kind),),  # type: ignore[arg-type]
    )
    outcome = _read(monkeypatch, _FakeProvider(contents=contents))

    assert outcome.status == "partial"
    assert outcome.errors[0].code == code
    assert outcome.errors[0].section == "tasks"


def test_issues_on_every_section_with_no_usable_data_is_failed(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    contents = EntityContents(
        issues=(
            SectionIssue(section="files"),
            SectionIssue(section="notes"),
            SectionIssue(section="tasks"),
        )
    )
    outcome = _read(monkeypatch, _FakeProvider(contents=contents))

    assert outcome.status == "failed"
    assert outcome.files == () and outcome.notes == () and outcome.task_lists == ()
    assert [error.section for error in outcome.errors] == ["files", "notes", "tasks"]
    assert all(error.code == "provider_read_failed" for error in outcome.errors)


def test_a_fully_read_empty_section_counts_as_the_usable_portion(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Contract: "A completely read, empty supported section is also usable."

    A file-read failure alongside empty (error-free) notes and tasks is a
    partial read of a present entity, not a failed one.
    """
    contents = EntityContents(issues=(SectionIssue(section="files"),))
    outcome = _read(monkeypatch, _FakeProvider(contents=contents))

    assert outcome.status == "partial"
    assert outcome.errors[0].section == "files"


def test_contents_timeout_is_a_failure(monkeypatch: pytest.MonkeyPatch) -> None:
    provider = _FakeProvider(contents=EntityContents(), contents_delay=30)
    runtime = _activated(
        monkeypatch,
        _records_json(_record()),
        _FakeEntryPoint("sample", _RecordingFactory(build=lambda: provider)),
        timeout_seconds=0.05,
    )
    outcome = asyncio.run(
        runtime.read_entity(runtime.select(None)[0], ("projects", "travel"))
    )

    assert outcome.status == "failed"
    assert outcome.files == () and outcome.notes == () and outcome.task_lists == ()
    assert len(outcome.errors) == 1
    assert outcome.errors[0].code == "provider_timeout"
    assert outcome.errors[0].section is None  # a whole-read error, not scoped


def test_contents_read_exception_fails_without_leaking_its_text(
    monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    provider = _FakeProvider(contents_raises=RuntimeError("api_key=abc123 exploded"))
    with caplog.at_level(logging.WARNING):
        outcome = _read(monkeypatch, provider)

    assert outcome.status == "failed"
    assert outcome.errors[0].code == "provider_read_failed"
    assert "abc123" not in outcome.errors[0].message
    assert outcome.errors[0].message != ""
    # The log names the Provider and the failure class, never the text.
    assert "abc123" not in caplog.text
    assert "RuntimeError" in caplog.text
    assert "alpha" in caplog.text


def test_contents_of_an_unavailable_provider_is_unavailable(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    runtime = _activated(monkeypatch, _records_json(_record(plugin="absent")))
    (provider,) = runtime.select(None)
    outcome = asyncio.run(
        runtime.read_entity(provider, ("projects", "travel"))
    )

    assert outcome.status == "failed"
    assert outcome.errors[0].code == "provider_unavailable"
    assert outcome.errors[0].section is None


@pytest.mark.parametrize(
    ("contents", "section"),
    [
        (EntityContents(files=(File(title="T", relative_path=""),)), "files"),
        (EntityContents(files=(File(title="T", relative_path="a/../b.pdf"),)), "files"),
        (
            EntityContents(
                files=(File(title="T", relative_path="f.pdf", size_bytes=-1),)
            ),
            "files",
        ),
        (
            EntityContents(
                files=(File(title="T", relative_path="f.pdf", size_bytes=9007199254740992),)
            ),
            "files",
        ),
        (
            EntityContents(
                files=(File(title="T", relative_path="f.pdf", mime_type=""),)
            ),
            "files",
        ),
        (
            EntityContents(
                files=(
                    File(
                        title="T",
                        relative_path="f.pdf",
                        created_at=datetime(2026, 1, 1),  # naive: not timezone-aware
                    ),
                )
            ),
            "files",
        ),
        (
            EntityContents(
                files=(File(title="T", relative_path="f.pdf", source_url="not-a-uri"),)
            ),
            "files",
        ),
        (EntityContents(files=(File(title=None, relative_path="f.pdf"),)), "files"),  # type: ignore[arg-type]
        (EntityContents(notes=(Note(title="N", relative_path=""),)), "notes"),
        (
            EntityContents(
                task_lists=(TaskList(name="L", tasks=(Task(title="T", relative_path="p.md", status="done"),)),)
            ),
            "tasks",
        ),
        (
            EntityContents(
                task_lists=(
                    TaskList(
                        name="L",
                        tasks=(
                            Task(
                                title="T",
                                relative_path="p.md",
                                status="open",
                                due_date=datetime(2026, 1, 1),  # a calendar date, not a timestamp
                            ),
                        ),
                    ),
                )
            ),
            "tasks",
        ),
        (
            EntityContents(
                task_lists=(
                    TaskList(
                        name="L",
                        tasks=(Task(title="T", relative_path="p.md", status="open", children=None),),
                    ),
                )
            ),
            "tasks",
        ),
        (
            EntityContents(
                task_lists=(
                    TaskList(
                        name="L",
                        tasks=(Task(title="T", relative_path="p.md", status="open", children=(object(),)),),
                    ),
                )
            ),
            "tasks",
        ),
        (
            EntityContents(task_lists=(TaskList(name="L", tasks=(object(),)),)),
            "tasks",
        ),
        (EntityContents(task_lists=(TaskList(name=5, tasks=()),)), "tasks"),  # type: ignore[arg-type]
    ],
    ids=[
        "empty-path",
        "dot-dot-segment",
        "negative-size",
        "oversized-size",
        "empty-mime-type",
        "naive-timestamp",
        "relative-source-url",
        "non-string-title",
        "note-empty-path",
        "task-bad-status",
        "task-datetime-due-date",
        "task-children-none",
        "task-invalid-child",
        "task-not-an-item",
        "task-list-bad-name",
    ],
)
def test_invalid_items_are_dropped_with_a_section_scoped_contract_error(
    monkeypatch: pytest.MonkeyPatch, contents: EntityContents, section: str
) -> None:
    outcome = _read(monkeypatch, _FakeProvider(contents=contents))

    assert outcome.status == "partial"  # the other sections stay usable
    assert len(outcome.errors) == 1
    error = outcome.errors[0]
    assert error.code == "provider_contract_error"
    assert error.section == section
    assert error.message != ""


def test_invalid_item_is_dropped_while_valid_siblings_survive(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    good = File(title="Good", relative_path="good.pdf")
    contents = EntityContents(files=(good, File(title="Bad", relative_path="")))
    outcome = _read(monkeypatch, _FakeProvider(contents=contents))

    assert outcome.status == "partial"
    assert outcome.files == (good,)
    assert len(outcome.errors) == 1
    assert outcome.errors[0].code == "provider_contract_error"
    assert outcome.errors[0].section == "files"


@pytest.mark.parametrize(
    "contents",
    [
        "not an EntityContents",  # no collections at all
        EntityContents(files=5),  # a section is not a collection
        EntityContents(issues=5),  # issues is not a collection
        EntityContents(issues=(SectionIssue(section="misc"),)),  # unknown section
        EntityContents(issues=(SectionIssue(section="files", kind="weird"),)),  # unknown kind
    ],
    ids=[
        "no-collections",
        "section-not-a-collection",
        "issues-not-a-collection",
        "unknown-issue-section",
        "unknown-issue-kind",
    ],
)
def test_unscopedable_violations_fail_the_whole_read(
    monkeypatch: pytest.MonkeyPatch, contents: Any
) -> None:
    """A violation the dashboard cannot scope to a section discards the
    whole result: no usable portion, one whole-read contract error."""
    outcome = _read(monkeypatch, _FakeProvider(contents=contents))

    assert outcome.status == "failed"
    assert outcome.files == () and outcome.notes == () and outcome.task_lists == ()
    assert len(outcome.errors) == 1
    assert outcome.errors[0].code == "provider_contract_error"
    assert outcome.errors[0].section is None


# --------------------------------------------------------------------------
# Shutdown cleanup.
# --------------------------------------------------------------------------


def test_shutdown_closes_every_initialized_instance(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    factory = _RecordingFactory()
    runtime = _activated(
        monkeypatch,
        _records_json(_record("alpha"), _record("beta"), _record("gamma", plugin="absent")),
        _FakeEntryPoint("sample", factory),
    )
    asyncio.run(runtime.aclose())

    assert [instance.closed for instance in factory.instances] == [True, True]
    assert len(factory.calls) == 2  # the unavailable record never activated


def test_close_failure_does_not_stop_the_other_closes(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    first = _FakeProvider(close_raises=RuntimeError("close failed"))
    second = _FakeProvider()
    built = [first, second]  # activation pops in config order
    runtime = _activated(
        monkeypatch,
        _records_json(_record("alpha"), _record("beta")),
        _FakeEntryPoint("sample", _RecordingFactory(build=lambda: built.pop(0))),
    )
    asyncio.run(runtime.aclose())  # must not raise

    assert first.closed is False  # its close raised
    assert second.closed is True  # the other instance still closed


def test_shutdown_without_activation_is_harmless(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    runtime = ProviderRuntime(parse_provider_records(_records_json(_record())))
    asyncio.run(runtime.aclose())  # never activated; nothing to close
