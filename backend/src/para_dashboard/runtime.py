"""Provider runtime: deployment configuration, activation, and isolated reads.

The oracles are ``docs/provider-interface.md`` (the Python Provider contract)
and ``docs/openapi.yaml`` (what clients see). The runtime owns the dashboard
side of the Provider contract (issue #22, resolving wayfinder #2/#4/#5/#10):

- **Configuration.** ``PARA_PROVIDERS`` holds a JSON list of Provider records
  (``id``, ``displayName``, ``plugin``, optional ``settings`` and
  ``credentials``), read at startup and applied on restart. An invalid
  deployment fails startup with a clear error that never quotes configured
  values; a record that cannot be represented on the stream is an error, not
  something to silently drop.
- **Activation.** At startup the factory registered under each record's
  ``plugin`` key in the ``para_dashboard.providers`` entry-point group is
  called once, with the record's settings and credentials as separate
  mappings. Missing, ambiguous, or failing registrations and failed
  initialization make only the affected Provider unavailable; every other
  Provider stays active.
- **Reads.** Every enumeration, entity-contents read, note-body read, and
  file open runs under the deployment's per-Provider timeout
  (``PARA_PROVIDER_TIMEOUT_SECONDS``, default 15). A timeout is a failure,
  never evidence of absence. A file download's chunks are waited on
  per block, so one slow block fails the transfer instead of the open.
- **Validation.** Results are checked against the contract before they reach
  the API: entity categories are valid, normalized names are nonempty, and a
  Provider may report at most one entity per normalized key — colliding
  reports are rejected together while other usable reports survive. Contents
  items are checked field by field; invalid items are dropped with a
  section-scoped contract error while valid siblings survive.
- **Safety.** Failures become fixed, client-safe codes and messages;
  exception text, settings, and credentials never leave the runtime — not
  even in logs, which name the Provider and the failure class, and internal
  contract-violation messages, which are built from fixed strings only.
- **Cleanup.** Initialized instances are closed (``aclose()``) at shutdown.
"""

from __future__ import annotations

import asyncio
import json
import logging
import math
from collections.abc import AsyncIterator, Awaitable, Callable, Mapping, Sequence
from dataclasses import dataclass
from datetime import date, datetime
from importlib.metadata import entry_points
from typing import Literal
from urllib.parse import urlsplit

from para_dashboard.provider import (
    PROVIDER_ENTRY_POINT_GROUP,
    Category,
    ContentKind,
    EntityKey,
    File,
    FileDownload,
    Note,
    Provider,
    ProviderContractError,
    Task,
    TaskList,
    normalize_entity_name,
)

logger = logging.getLogger(__name__)

#: Deployment setting holding the Provider configuration JSON (wayfinder #10).
PROVIDERS_ENV_VAR = "PARA_PROVIDERS"
#: Deployment setting for the per-Provider read timeout, in seconds.
TIMEOUT_ENV_VAR = "PARA_PROVIDER_TIMEOUT_SECONDS"
#: The contract's default timeout (docs/openapi.yaml: "configurable
#: 15-second default per read").
DEFAULT_TIMEOUT_SECONDS = 15.0

_RECORD_KEYS = frozenset({"id", "displayName", "plugin", "settings", "credentials"})
_REQUIRED_RECORD_KEYS = ("id", "displayName", "plugin")
_OPTIONAL_RECORD_KEYS = ("settings", "credentials")
_CATEGORIES = frozenset({"projects", "areas", "resources", "archives"})

IssueCode = Literal[
    "provider_unavailable",
    "provider_timeout",
    "provider_read_failed",
    "provider_contract_error",
]

#: Fixed, client-safe messages per failure code. The contract: the dashboard
#: "does not expose exception text, settings, or credentials", so no failure
#: message is ever built from Provider-supplied data.
_SAFE_MESSAGES: dict[IssueCode, str] = {
    "provider_unavailable": "The Provider could not be loaded or initialized.",
    "provider_timeout": "The Provider read timed out.",
    "provider_read_failed": "The Provider could not complete the read.",
    "provider_contract_error": "The Provider returned a result the dashboard cannot use.",
}


class ProviderConfigError(ValueError):
    """The deployment Provider configuration is invalid; startup fails."""


@dataclass(frozen=True, kw_only=True)
class ProviderRecord:
    """One configured Provider: stable ID, display name, plugin key, and the
    separate settings and credentials mappings passed to its factory."""

    id: str
    display_name: str
    plugin: str
    settings: Mapping[str, object]
    credentials: Mapping[str, object]


@dataclass(frozen=True, kw_only=True)
class ActiveProvider:
    """A configured Provider whose plugin loaded and whose factory returned a
    ready instance at startup."""

    record: ProviderRecord
    instance: Provider
    source_app_name: str


@dataclass(frozen=True, kw_only=True)
class UnavailableProvider:
    """A configured Provider whose plugin registration or activation failed.

    ``reason`` is a server-side diagnostic for logs only; clients see the
    fixed ``provider_unavailable`` message, never this text.
    """

    record: ProviderRecord
    reason: str


ProviderSelection = ActiveProvider | UnavailableProvider


@dataclass(frozen=True, kw_only=True)
class ListedEntity:
    """One surviving entity from a Provider enumeration.

    ``name`` is the contributing Provider's original display spelling;
    ``normalized_name`` is the comparison identity the API encodes as
    ``entityRef``.
    """

    category: Category
    name: str
    normalized_name: str


@dataclass(frozen=True, kw_only=True)
class ListError:
    """One client-safe enumeration error. ``entity`` is the affected logical
    address ``(category, normalized_name)`` when the error is scoped to one
    entity, and ``None`` for a whole-read error."""

    code: IssueCode
    message: str
    entity: tuple[Category, str] | None = None


@dataclass(frozen=True, kw_only=True)
class EntityListOutcome:
    """The validated outcome of one Provider's enumeration.

    ``success`` has no errors; ``failed`` has at least one error and no
    usable entities; ``partial`` keeps the usable portion alongside errors.
    """

    provider_id: str
    status: Literal["success", "partial", "failed"]
    entities: tuple[ListedEntity, ...] = ()
    errors: tuple[ListError, ...] = ()


#: The contract's maximum reported file size (docs/openapi.yaml: File.sizeBytes
#: maximum; a nonnegative byte count at most 9007199254740991).
_MAX_SIZE_BYTES = 9_007_199_254_740_991

_SECTIONS: tuple[ContentKind, ...] = ("files", "notes", "tasks")


@dataclass(frozen=True, kw_only=True)
class ContentsError:
    """One client-safe contents error. ``section`` scopes the error to one
    content kind; it is ``None`` for a whole-read error, which the wire
    contract requires for results that establish nothing."""

    code: IssueCode
    message: str
    section: ContentKind | None = None


@dataclass(frozen=True, kw_only=True)
class ContentsOutcome:
    """The validated outcome of one Provider's entity-contents read.

    ``absent`` confirms absence (the Provider returned ``None``); ``success``
    confirms presence with no errors (the arrays may all be empty);
    ``partial`` confirms presence and keeps the usable portion alongside
    scoped errors; ``failed`` has errors and no usable portion, and
    establishes neither presence nor absence.
    """

    provider_id: str
    status: Literal["success", "partial", "failed", "absent"]
    files: tuple[File, ...] = ()
    notes: tuple[Note, ...] = ()
    task_lists: tuple[TaskList, ...] = ()
    errors: tuple[ContentsError, ...] = ()


@dataclass(frozen=True, kw_only=True)
class ReadError:
    """One client-safe item-read error (a note body or a file open). Unlike
    contents errors, an item read has no sections: every error scopes to the
    whole read."""

    code: IssueCode
    message: str


@dataclass(frozen=True, kw_only=True)
class NoteOutcome:
    """The validated outcome of one Provider's note-body read.

    ``absent`` confirms the note does not exist (the Provider returned
    ``None``); ``success`` carries the Markdown body — including the empty
    string, a valid empty note; ``failed`` establishes neither.
    """

    provider_id: str
    status: Literal["success", "failed", "absent"]
    markdown: str | None = None
    errors: tuple[ReadError, ...] = ()


async def _noop_terminate() -> None:
    """The termination handle of an outcome that owns nothing (absent or
    failed file opens): callable, like every handle, and safe to call any
    number of times."""


@dataclass(frozen=True, kw_only=True)
class FileOutcome:
    """The validated outcome of opening one file from one Provider.

    ``absent`` confirms the file does not exist (the Provider's context
    yielded ``None``); ``success`` carries the canonical download and the
    handle that terminates the Provider's context; ``failed`` establishes
    neither. ``terminate`` is present in every status: idempotent, safe to
    call unconditionally, and the API's deterministic cleanup hook.
    """

    provider_id: str
    status: Literal["success", "failed", "absent"]
    download: FileDownload | None = None
    errors: tuple[ReadError, ...] = ()
    terminate: Callable[[], Awaitable[None]] = _noop_terminate


class _ContractViolation(Exception):
    """A Provider result violates the contract in a way that cannot be scoped
    to one entity, so the whole read fails as a contract error."""


def _as_collection(raw: object, description: str) -> list[object]:
    """One reported collection as a list; a value that cannot be iterated at
    all is a violation (the fixed ``description`` never quotes the value)."""
    try:
        return list(raw)
    except TypeError:
        raise _ContractViolation(f"{description} is not a collection") from None


def _valid_relative_path(path: str) -> bool:
    """A nonempty, well-formed slash-delimited relative reference: no empty
    and no ``..`` segments (the contract: a path "within an entity")."""
    if path == "":
        return False
    return all(part != "" and part != ".." for part in path.split("/"))


def _valid_optional_uri(value: object) -> bool:
    """``None`` or an absolute URI string (the contract: Source App links,
    when supplied, are absolute URIs)."""
    if value is None:
        return True
    if not isinstance(value, str) or value == "":
        return False
    try:
        return urlsplit(value).scheme != ""
    except ValueError:
        return False


def _valid_timestamp(value: object) -> bool:
    """``None`` or a timezone-aware datetime (the contract: timestamps are
    timezone-aware)."""
    if value is None:
        return True
    return isinstance(value, datetime) and value.utcoffset() is not None


def _contents_status(
    files: tuple[File, ...],
    notes: tuple[Note, ...],
    task_lists: tuple[TaskList, ...],
    errors: list[ContentsError],
) -> Literal["success", "partial", "failed"]:
    """The per-Provider contents status for a validated result.

    No errors is ``success`` (the entity is present even when every array is
    empty). Errors with a surviving usable portion — surviving items, or a
    section that was read without error even when empty — is ``partial``.
    Errors with no usable portion (a whole-read error, or errors on every
    section) is ``failed``, which establishes neither presence nor absence.
    """
    if not errors:
        return "success"
    if files or notes or task_lists:
        return "partial"
    if any(error.section is None for error in errors):
        return "failed"
    errored = {error.section for error in errors}
    if set(_SECTIONS) <= errored:
        return "failed"
    return "partial"


def parse_provider_records(raw: str | None) -> tuple[ProviderRecord, ...]:
    """Parse the ``PARA_PROVIDERS`` deployment value into Provider records.

    Unset configures no Providers. Anything else must be a JSON array of
    records with non-blank ``id``/``displayName``/``plugin`` strings, optional
    JSON-object ``settings``/``credentials``, no unknown fields, and unique
    IDs. Errors name the record position and field, never a configured value.
    """
    if raw is None:
        return ()
    try:
        document = json.loads(raw)
    except json.JSONDecodeError as exc:
        raise ProviderConfigError(
            f"{PROVIDERS_ENV_VAR} is not valid JSON (line {exc.lineno}, column {exc.colno})."
        ) from exc
    if not isinstance(document, list):
        raise ProviderConfigError(
            f"{PROVIDERS_ENV_VAR} must be a JSON array of Provider records."
        )

    records: list[ProviderRecord] = []
    seen_ids: set[str] = set()
    for index, entry in enumerate(document, start=1):
        if not isinstance(entry, dict):
            raise ProviderConfigError(
                f"{PROVIDERS_ENV_VAR} record {index} is not a JSON object."
            )
        unknown = sorted(set(entry) - _RECORD_KEYS)
        if unknown:
            raise ProviderConfigError(
                f"{PROVIDERS_ENV_VAR} record {index} has unknown field(s): "
                f"{', '.join(unknown)}."
            )
        for key in _REQUIRED_RECORD_KEYS:
            if key not in entry:
                raise ProviderConfigError(
                    f"{PROVIDERS_ENV_VAR} record {index} is missing required field '{key}'."
                )
        values: dict[str, object] = {}
        for key in _REQUIRED_RECORD_KEYS:
            value = entry[key]
            if not isinstance(value, str) or value.strip() == "":
                raise ProviderConfigError(
                    f"{PROVIDERS_ENV_VAR} record {index} field '{key}' must be a "
                    "non-blank string."
                )
            values[key] = value
        for key in _OPTIONAL_RECORD_KEYS:
            value = entry.get(key, {})
            if not isinstance(value, dict):
                raise ProviderConfigError(
                    f"{PROVIDERS_ENV_VAR} record {index} field '{key}' must be a JSON object."
                )
            values[key] = value
        provider_id = str(values["id"])
        if provider_id in seen_ids:
            raise ProviderConfigError(
                f"{PROVIDERS_ENV_VAR} record {index} repeats a Provider ID."
            )
        seen_ids.add(provider_id)
        records.append(
            ProviderRecord(
                id=provider_id,
                display_name=str(values["displayName"]),
                plugin=str(values["plugin"]),
                settings=values["settings"],
                credentials=values["credentials"],
            )
        )
    return tuple(records)


def parse_timeout_seconds(raw: str | None) -> float:
    """Parse the ``PARA_PROVIDER_TIMEOUT_SECONDS`` deployment value.

    Unset uses :data:`DEFAULT_TIMEOUT_SECONDS`. The value must be a finite
    positive number of seconds.
    """
    if raw is None:
        return DEFAULT_TIMEOUT_SECONDS
    try:
        seconds = float(raw)
    except ValueError as exc:
        raise ProviderConfigError(
            f"{TIMEOUT_ENV_VAR} must be a positive number of seconds."
        ) from exc
    if not math.isfinite(seconds) or seconds <= 0:
        raise ProviderConfigError(
            f"{TIMEOUT_ENV_VAR} must be a positive number of seconds."
        )
    return seconds


class ProviderRuntime:
    """The dashboard-side Provider contract: activation, selection, reads,
    and shutdown, for one application instance."""

    def __init__(
        self,
        records: Sequence[ProviderRecord],
        *,
        timeout_seconds: float = DEFAULT_TIMEOUT_SECONDS,
    ) -> None:
        self._records = tuple(records)
        self._timeout_seconds = timeout_seconds
        self._selection: tuple[ProviderSelection, ...] = ()

    async def activate(self) -> None:
        """Resolve and call each record's factory once, at startup.

        A record whose plugin is missing, ambiguously registered, or fails to
        initialize becomes unavailable; the others activate normally.
        """
        selection: list[ProviderSelection] = []
        for record in self._records:
            selection.append(await self._activate_record(record))
        self._selection = tuple(selection)
        active = sum(isinstance(provider, ActiveProvider) for provider in selection)
        logger.info(
            "Activated %d of %d configured Provider(s).", active, len(selection)
        )

    async def _activate_record(self, record: ProviderRecord) -> ProviderSelection:
        try:
            matches = [
                candidate
                for candidate in entry_points(group=PROVIDER_ENTRY_POINT_GROUP)
                if candidate.name == record.plugin
            ]
        except Exception as exc:  # pragma: no cover - entry-point discovery itself failing
            logger.warning(
                "Provider '%s': plugin discovery failed (%s).",
                record.id,
                type(exc).__name__,
            )
            return UnavailableProvider(record=record, reason="plugin discovery failed")
        if not matches:
            return UnavailableProvider(
                record=record, reason=f"no plugin registered as '{record.plugin}'"
            )
        if len(matches) > 1:
            return UnavailableProvider(
                record=record,
                reason=f"ambiguous plugin registration '{record.plugin}' ({len(matches)} matches)",
            )
        try:
            factory = matches[0].load()
            instance = await factory(
                settings=record.settings, credentials=record.credentials
            )
            source_app_name = instance.source_app_name
            if not source_app_name:
                return UnavailableProvider(
                    record=record, reason="instance reports an empty source_app_name"
                )
            if not instance.capabilities:
                return UnavailableProvider(
                    record=record, reason="instance reports no capabilities"
                )
        except Exception as exc:
            logger.warning(
                "Provider '%s' failed to activate (%s).",
                record.id,
                type(exc).__name__,
            )
            return UnavailableProvider(
                record=record, reason="plugin loading or factory failed"
            )
        return ActiveProvider(
            record=record, instance=instance, source_app_name=source_app_name
        )

    def select(self, provider_filter: str | None) -> tuple[ProviderSelection, ...]:
        """The selected Providers in configuration order.

        ``None`` selects every configured Provider, including unavailable
        ones (the start line lists them); a filter selects exactly the record
        with that ID, and an unknown ID selects nothing.
        """
        if provider_filter is None:
            return self._selection
        return tuple(
            provider
            for provider in self._selection
            if provider.record.id == provider_filter
        )

    def find(self, provider_id: str) -> ProviderRecord | None:
        """The configured record with this ID, available or not."""
        for record in self._records:
            if record.id == provider_id:
                return record
        return None

    async def list_entities(self, provider: ProviderSelection) -> EntityListOutcome:
        """Enumerate one selected Provider under the per-Provider timeout.

        Never raises: an unavailable Provider, a timeout, a contract
        violation, or any other failure becomes a failed outcome with a
        client-safe error.
        """
        if isinstance(provider, UnavailableProvider):
            return self._failed(provider.record.id, "provider_unavailable")
        try:
            async with asyncio.timeout(self._timeout_seconds):
                result = await provider.instance.list_entities()
        except TimeoutError:
            logger.warning(
                "Provider '%s' enumeration timed out after %ss.",
                provider.record.id,
                self._timeout_seconds,
            )
            return self._failed(provider.record.id, "provider_timeout")
        except ProviderContractError as exc:
            logger.warning(
                "Provider '%s' reported a contract violation (%s).",
                provider.record.id,
                type(exc).__name__,
            )
            return self._failed(provider.record.id, "provider_contract_error")
        except Exception as exc:
            logger.warning(
                "Provider '%s' enumeration failed (%s).",
                provider.record.id,
                type(exc).__name__,
            )
            return self._failed(provider.record.id, "provider_read_failed")
        return self._outcome_from_result(provider.record.id, result)

    async def read_entity(
        self, provider: ProviderSelection, entity: EntityKey
    ) -> ContentsOutcome:
        """Read one entity's contents from one selected Provider under the
        per-Provider timeout.

        Never raises: an unavailable Provider, a timeout, a contract
        violation, or any other failure becomes a failed outcome with a
        client-safe error. ``None`` from the Provider confirms absence;
        everything else is validated by shape and rebuilt as canonical
        contract instances before it reaches the API.
        """
        if isinstance(provider, UnavailableProvider):
            return self._failed_contents(provider.record.id, "provider_unavailable")
        try:
            async with asyncio.timeout(self._timeout_seconds):
                result = await provider.instance.read_entity(entity)
        except TimeoutError:
            logger.warning(
                "Provider '%s' entity contents read timed out after %ss.",
                provider.record.id,
                self._timeout_seconds,
            )
            return self._failed_contents(provider.record.id, "provider_timeout")
        except ProviderContractError as exc:
            logger.warning(
                "Provider '%s' entity contents read reported a contract violation (%s).",
                provider.record.id,
                type(exc).__name__,
            )
            return self._failed_contents(provider.record.id, "provider_contract_error")
        except Exception as exc:
            logger.warning(
                "Provider '%s' entity contents read failed (%s).",
                provider.record.id,
                type(exc).__name__,
            )
            return self._failed_contents(provider.record.id, "provider_read_failed")
        if result is None:
            return ContentsOutcome(provider_id=provider.record.id, status="absent")
        return self._contents_from_result(provider.record.id, result)

    async def read_note(
        self, provider: ProviderSelection, entity: EntityKey, relative_path: str
    ) -> NoteOutcome:
        """Read one note's Markdown body from one selected Provider under the
        per-Provider timeout.

        Never raises: an unavailable Provider, a timeout, or any other
        failure becomes a failed outcome with a client-safe error. ``None``
        from the Provider confirms absence; the empty string is a valid
        empty note. Anything that is neither ``str`` nor ``None`` is a
        contract error.
        """
        if isinstance(provider, UnavailableProvider):
            return self._failed_note(provider.record.id, "provider_unavailable")
        try:
            async with asyncio.timeout(self._timeout_seconds):
                result = await provider.instance.read_note(entity, relative_path)
        except TimeoutError:
            logger.warning(
                "Provider '%s' note body read timed out after %ss.",
                provider.record.id,
                self._timeout_seconds,
            )
            return self._failed_note(provider.record.id, "provider_timeout")
        except ProviderContractError as exc:
            logger.warning(
                "Provider '%s' note body read reported a contract violation (%s).",
                provider.record.id,
                type(exc).__name__,
            )
            return self._failed_note(provider.record.id, "provider_contract_error")
        except Exception as exc:
            logger.warning(
                "Provider '%s' note body read failed (%s).",
                provider.record.id,
                type(exc).__name__,
            )
            return self._failed_note(provider.record.id, "provider_read_failed")
        if result is None:
            return NoteOutcome(provider_id=provider.record.id, status="absent")
        if not isinstance(result, str):
            return self._failed_note(provider.record.id, "provider_contract_error")
        return NoteOutcome(
            provider_id=provider.record.id, status="success", markdown=result
        )

    async def open_file(
        self, provider: ProviderSelection, entity: EntityKey, relative_path: str
    ) -> FileOutcome:
        """Open one file from one selected Provider under the per-Provider
        timeout.

        Never raises: an unavailable Provider, an open timeout, an enter
        failure, or any other failure becomes a failed outcome with a
        client-safe error. ``None`` from the context confirms absence and
        exits the context immediately. After a successful enter the runtime
        owns the context: the download's chunks are rebuilt as a stream that
        waits per block under the same timeout, terminates the context when
        it ends (normally, failed, or closed), and the outcome's
        ``terminate`` handle exits it idempotently for the API's cleanup.
        """
        if isinstance(provider, UnavailableProvider):
            return self._failed_file(provider.record.id, "provider_unavailable")
        try:
            async with asyncio.timeout(self._timeout_seconds):
                context = provider.instance.open_file(entity, relative_path)
                download = await context.__aenter__()
        except TimeoutError:
            logger.warning(
                "Provider '%s' file open timed out after %ss.",
                provider.record.id,
                self._timeout_seconds,
            )
            return self._failed_file(provider.record.id, "provider_timeout")
        except ProviderContractError as exc:
            logger.warning(
                "Provider '%s' file open reported a contract violation (%s).",
                provider.record.id,
                type(exc).__name__,
            )
            return self._failed_file(provider.record.id, "provider_contract_error")
        except Exception as exc:
            logger.warning(
                "Provider '%s' file open failed (%s).",
                provider.record.id,
                type(exc).__name__,
            )
            return self._failed_file(provider.record.id, "provider_read_failed")
        if download is None:
            await self._exit_file_context(context, provider.record.id)
            return FileOutcome(provider_id=provider.record.id, status="absent")
        try:
            filename, chunks, mime_type, size_bytes = self._validate_download(download)
        except _ContractViolation as exc:
            logger.warning(
                "Provider '%s' returned an unusable file download: %s",
                provider.record.id,
                exc,
            )
            await self._exit_file_context(context, provider.record.id)
            return self._failed_file(provider.record.id, "provider_contract_error")

        chunk_iter = chunks.__aiter__()
        terminated = False

        async def terminate() -> None:
            nonlocal terminated
            if terminated:
                return
            terminated = True
            await self._exit_file_context(context, provider.record.id)

        async def stream() -> AsyncIterator[bytes]:
            try:
                while True:
                    try:
                        async with asyncio.timeout(self._timeout_seconds):
                            block = await chunk_iter.__anext__()
                    except StopAsyncIteration:
                        return
                    yield block
            finally:
                await terminate()

        return FileOutcome(
            provider_id=provider.record.id,
            status="success",
            download=FileDownload(
                filename=filename,
                chunks=stream(),
                mime_type=mime_type,
                size_bytes=size_bytes,
            ),
            terminate=terminate,
        )

    async def aclose(self) -> None:
        """Close every initialized instance at shutdown, in configuration
        order. A failing close is logged and does not stop the others."""
        for provider in self._selection:
            if isinstance(provider, ActiveProvider):
                try:
                    await provider.instance.aclose()
                except Exception as exc:
                    logger.warning(
                        "Provider '%s' failed to close cleanly (%s).",
                        provider.record.id,
                        type(exc).__name__,
                    )

    def _failed(self, provider_id: str, code: IssueCode) -> EntityListOutcome:
        return EntityListOutcome(
            provider_id=provider_id,
            status="failed",
            errors=(
                ListError(code=code, message=_SAFE_MESSAGES[code]),
            ),
        )

    def _outcome_from_result(
        self, provider_id: str, result: object
    ) -> EntityListOutcome:
        try:
            entities, errors = self._validate_result(result)
        except _ContractViolation as exc:
            logger.warning(
                "Provider '%s' returned an unusable result: %s", provider_id, exc
            )
            return self._failed(provider_id, "provider_contract_error")
        if not errors:
            status: Literal["success", "partial", "failed"] = "success"
        elif not entities:
            status = "failed"
        else:
            status = "partial"
        return EntityListOutcome(
            provider_id=provider_id, status=status, entities=tuple(entities), errors=tuple(errors)
        )

    def _validate_result(
        self, result: object
    ) -> tuple[list[ListedEntity], list[ListError]]:
        """Validate one enumeration structurally against the contract.

        Plugins are independent distributions, so the result is checked by
        shape, not by class. Returns the surviving entities (Provider order)
        and the scoped errors: one per colliding normalized key, then the
        reported issues. A violation that cannot be scoped to one entity
        raises :class:`_ContractViolation`.
        """
        raw_entities = getattr(result, "entities", None)
        raw_issues = getattr(result, "issues", None)
        if raw_entities is None or raw_issues is None:
            raise _ContractViolation("result has no entities/issues collections")

        reported: list[tuple[Category, str, str]] = []
        for entity in raw_entities:
            reported.append(self._validate_entity(entity))

        # Collisions: a Provider may report at most one entity per normalized
        # key; colliding reports are rejected together (wayfinder #4).
        counts: dict[tuple[str, str], int] = {}
        for category, _name, normalized in reported:
            key = (category, normalized)
            counts[key] = counts.get(key, 0) + 1

        entities: list[ListedEntity] = []
        errors: list[ListError] = []
        collided: set[tuple[str, str]] = set()
        for category, name, normalized in reported:
            key = (category, normalized)
            if counts[key] > 1:
                if key not in collided:
                    collided.add(key)
                    errors.append(
                        ListError(
                            code="provider_contract_error",
                            message=_SAFE_MESSAGES["provider_contract_error"],
                            entity=(category, normalized),
                        )
                    )
                continue
            entities.append(
                ListedEntity(
                    category=category, name=name, normalized_name=normalized
                )
            )

        for issue in raw_issues:
            category, normalized = self._validate_issue_entity(
                getattr(issue, "entity", None)
            )
            kind = getattr(issue, "kind", None)
            if kind == "read_failed":
                code: IssueCode = "provider_read_failed"
            elif kind == "contract_error":
                code = "provider_contract_error"
            else:
                raise _ContractViolation("an entity issue reports an unknown kind")
            errors.append(
                ListError(
                    code=code,
                    message=_SAFE_MESSAGES[code],
                    entity=(category, normalized),
                )
            )
        return entities, errors

    def _validate_entity(self, entity: object) -> tuple[Category, str, str]:
        """One reported entity as ``(category, display name, normalized
        name)``; anything unrepresentable is a contract violation."""
        try:
            category, name = entity
        except (TypeError, ValueError):
            raise _ContractViolation("an entity is not a (category, name) pair") from None
        if not isinstance(category, str) or category not in _CATEGORIES:
            raise _ContractViolation("an entity has an unknown category")
        if not isinstance(name, str):
            raise _ContractViolation("entity name is not a string")
        normalized = normalize_entity_name(name)
        if normalized == "":
            raise _ContractViolation("entity name normalizes to the empty string")
        return category, name, normalized

    def _validate_issue_entity(self, entity: object) -> tuple[Category, str]:
        """The address of a scoped issue as ``(category, normalized name)``;
        an issue the dashboard cannot address fails the whole read."""
        try:
            category, name = entity
        except (TypeError, ValueError):
            raise _ContractViolation("an issue entity is not a (category, name) pair") from None
        if not isinstance(category, str) or category not in _CATEGORIES:
            raise _ContractViolation("an issue entity has an unknown category")
        if not isinstance(name, str):
            raise _ContractViolation("issue entity name is not a string")
        normalized = normalize_entity_name(name)
        if normalized == "":
            raise _ContractViolation(
                "issue entity name normalizes to the empty string"
            )
        return category, normalized

    def _failed_contents(self, provider_id: str, code: IssueCode) -> ContentsOutcome:
        return ContentsOutcome(
            provider_id=provider_id,
            status="failed",
            errors=(
                ContentsError(code=code, message=_SAFE_MESSAGES[code]),
            ),
        )

    def _failed_note(self, provider_id: str, code: IssueCode) -> NoteOutcome:
        return NoteOutcome(
            provider_id=provider_id,
            status="failed",
            errors=(
                ReadError(code=code, message=_SAFE_MESSAGES[code]),
            ),
        )

    def _failed_file(self, provider_id: str, code: IssueCode) -> FileOutcome:
        return FileOutcome(
            provider_id=provider_id,
            status="failed",
            errors=(
                ReadError(code=code, message=_SAFE_MESSAGES[code]),
            ),
        )

    async def _exit_file_context(self, context: object, provider_id: str) -> None:
        """Exit an opened file context once the dashboard owns it no more.
        A failing exit is logged and never changes an outcome (the contract:
        the Provider releases what it acquired)."""
        try:
            await context.__aexit__(None, None, None)
        except Exception as exc:
            logger.warning(
                "Provider '%s' file context cleanup failed (%s).",
                provider_id,
                type(exc).__name__,
            )

    def _validate_download(
        self, download: object
    ) -> tuple[str, AsyncIterator[bytes], str | None, int | None]:
        """Validate one reported file download by shape: a nonempty
        ``filename``, an async ``chunks`` iterable, ``mime_type`` ``None`` or
        a nonempty string, and ``size_bytes`` ``None`` or a nonnegative
        integer within the contract maximum. Any violation fails the whole
        open (the fixed message never quotes the value)."""
        filename = getattr(download, "filename", None)
        if not isinstance(filename, str) or filename == "":
            raise _ContractViolation("a file download has no filename")
        chunks = getattr(download, "chunks", None)
        if chunks is None or not hasattr(chunks, "__aiter__"):
            raise _ContractViolation("a file download has no async chunk iterable")
        mime_type = getattr(download, "mime_type", None)
        if mime_type is not None and (
            not isinstance(mime_type, str) or mime_type == ""
        ):
            raise _ContractViolation("a file download has an invalid mime type")
        size_bytes = getattr(download, "size_bytes", None)
        if size_bytes is not None:
            # bool is an int subclass, but JSON true is not an integer.
            if isinstance(size_bytes, bool) or not isinstance(size_bytes, int):
                raise _ContractViolation("a file download has an invalid size")
            if size_bytes < 0 or size_bytes > _MAX_SIZE_BYTES:
                raise _ContractViolation("a file download has an invalid size")
        return filename, chunks, mime_type, size_bytes

    def _contents_from_result(
        self, provider_id: str, result: object
    ) -> ContentsOutcome:
        try:
            files, notes, task_lists, errors = self._validate_contents(result)
        except _ContractViolation as exc:
            logger.warning(
                "Provider '%s' returned an unusable contents result: %s",
                provider_id,
                exc,
            )
            return self._failed_contents(provider_id, "provider_contract_error")
        return ContentsOutcome(
            provider_id=provider_id,
            status=_contents_status(files, notes, task_lists, errors),
            files=files,
            notes=notes,
            task_lists=task_lists,
            errors=tuple(errors),
        )

    def _validate_contents(
        self, result: object
    ) -> tuple[tuple[File, ...], tuple[Note, ...], tuple[TaskList, ...], list[ContentsError]]:
        """Validate one contents result structurally against the contract.

        Plugins are independent distributions, so the result is checked by
        shape, not by class, and every surviving item is rebuilt as the
        canonical contract instance. Invalid individual items are dropped —
        one section-scoped contract error per affected section, while valid
        siblings survive. A violation that cannot be scoped raises
        :class:`_ContractViolation` and discards the whole result.
        """
        raw_files = getattr(result, "files", None)
        raw_notes = getattr(result, "notes", None)
        raw_task_lists = getattr(result, "task_lists", None)
        raw_issues = getattr(result, "issues", None)
        if (
            raw_files is None
            or raw_notes is None
            or raw_task_lists is None
            or raw_issues is None
        ):
            raise _ContractViolation(
                "result has no files/notes/task_lists/issues collections"
            )

        files, files_dropped = self._validate_files(raw_files)
        notes, notes_dropped = self._validate_notes(raw_notes)
        task_lists, task_lists_dropped = self._validate_task_lists(raw_task_lists)

        errors: list[ContentsError] = []
        for section, dropped in (
            ("files", files_dropped),
            ("notes", notes_dropped),
            ("tasks", task_lists_dropped),
        ):
            if dropped:
                errors.append(
                    ContentsError(
                        code="provider_contract_error",
                        message=_SAFE_MESSAGES["provider_contract_error"],
                        section=section,
                    )
                )

        issues = _as_collection(raw_issues, "issues")
        for issue in issues:
            section = getattr(issue, "section", None)
            if section not in _SECTIONS:
                raise _ContractViolation("an issue reports an unknown section")
            kind = getattr(issue, "kind", None)
            if kind == "read_failed":
                code: IssueCode = "provider_read_failed"
            elif kind == "contract_error":
                code = "provider_contract_error"
            else:
                raise _ContractViolation("an issue reports an unknown kind")
            errors.append(
                ContentsError(
                    code=code,
                    message=_SAFE_MESSAGES[code],
                    section=section,
                )
            )
        return files, notes, task_lists, errors

    def _validate_files(self, raw: object) -> tuple[tuple[File, ...], bool]:
        items = _as_collection(raw, "files")
        kept: list[File] = []
        dropped = False
        for item in items:
            validated = self._validate_file(item)
            if validated is None:
                dropped = True
            else:
                kept.append(validated)
        return tuple(kept), dropped

    def _validate_notes(self, raw: object) -> tuple[tuple[Note, ...], bool]:
        items = _as_collection(raw, "notes")
        kept: list[Note] = []
        dropped = False
        for item in items:
            validated = self._validate_note(item)
            if validated is None:
                dropped = True
            else:
                kept.append(validated)
        return tuple(kept), dropped

    def _validate_task_lists(
        self, raw: object
    ) -> tuple[tuple[TaskList, ...], bool]:
        lists = _as_collection(raw, "task_lists")
        kept: list[TaskList] = []
        dropped = False
        for entry in lists:
            validated = self._validate_task_list(entry)
            if validated is None:
                dropped = True
            else:
                task_list, list_dropped = validated
                if list_dropped:
                    dropped = True
                kept.append(task_list)
        return tuple(kept), dropped

    def _validate_task_list(self, entry: object) -> tuple[TaskList, bool] | None:
        """One reported task list as ``(list, dropped)``: invalid tasks are
        dropped while a list with a valid name survives. A list the dashboard
        cannot represent at all is ``None``."""
        name = getattr(entry, "name", None)
        if not isinstance(name, str):
            return None
        raw_tasks = getattr(entry, "tasks", None)
        if raw_tasks is None:
            return None
        try:
            tasks = list(raw_tasks)
        except TypeError:
            return None
        kept: list[Task] = []
        dropped = False
        for task in tasks:
            validated = self._validate_task(task)
            if validated is None:
                dropped = True
            else:
                kept.append(validated)
        return TaskList(name=name, tasks=tuple(kept)), dropped

    def _validate_task(self, task: object) -> Task | None:
        """One reported task, validated recursively; an invalid descendant
        invalidates its ancestors."""
        common = self._validate_item_fields(task)
        if common is None:
            return None
        title, relative_path, source_url, created_at, last_modified_at = common
        status = getattr(task, "status", None)
        if status not in ("open", "completed"):
            return None
        due_date = getattr(task, "due_date", None)
        if due_date is not None and (
            # A due date is a calendar date, not a timestamp; datetime is a
            # date subclass, so it is excluded explicitly.
            isinstance(due_date, datetime) or not isinstance(due_date, date)
        ):
            return None
        raw_children = getattr(task, "children", None)
        if raw_children is None:
            return None
        try:
            children = list(raw_children)
        except TypeError:
            return None
        kept: list[Task] = []
        for child in children:
            validated = self._validate_task(child)
            if validated is None:
                return None
            kept.append(validated)
        return Task(
            title=title,
            relative_path=relative_path,
            source_url=source_url,
            created_at=created_at,
            last_modified_at=last_modified_at,
            status=status,
            due_date=due_date,
            children=tuple(kept),
        )

    def _validate_file(self, item: object) -> File | None:
        common = self._validate_item_fields(item)
        if common is None:
            return None
        title, relative_path, source_url, created_at, last_modified_at = common
        size_bytes = getattr(item, "size_bytes", None)
        if size_bytes is not None:
            # bool is an int subclass, but JSON true is not an integer.
            if isinstance(size_bytes, bool) or not isinstance(size_bytes, int):
                return None
            if size_bytes < 0 or size_bytes > _MAX_SIZE_BYTES:
                return None
        mime_type = getattr(item, "mime_type", None)
        if mime_type is not None and (
            not isinstance(mime_type, str) or mime_type == ""
        ):
            return None
        return File(
            title=title,
            relative_path=relative_path,
            source_url=source_url,
            created_at=created_at,
            last_modified_at=last_modified_at,
            size_bytes=size_bytes,
            mime_type=mime_type,
        )

    def _validate_note(self, item: object) -> Note | None:
        common = self._validate_item_fields(item)
        if common is None:
            return None
        title, relative_path, source_url, created_at, last_modified_at = common
        return Note(
            title=title,
            relative_path=relative_path,
            source_url=source_url,
            created_at=created_at,
            last_modified_at=last_modified_at,
        )

    def _validate_item_fields(
        self, item: object
    ) -> tuple[str, str, str | None, datetime | None, datetime | None] | None:
        """The shared Item fields of one contribution as a tuple, or ``None``
        when the item is invalid."""
        title = getattr(item, "title", None)
        relative_path = getattr(item, "relative_path", None)
        if not isinstance(title, str):
            return None
        if not isinstance(relative_path, str) or not _valid_relative_path(
            relative_path
        ):
            return None
        source_url = getattr(item, "source_url", None)
        if not _valid_optional_uri(source_url):
            return None
        created_at = getattr(item, "created_at", None)
        last_modified_at = getattr(item, "last_modified_at", None)
        if not _valid_timestamp(created_at) or not _valid_timestamp(last_modified_at):
            return None
        return title, relative_path, source_url, created_at, last_modified_at
