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
- **Reads.** Every enumeration runs under the deployment's per-Provider
  timeout (``PARA_PROVIDER_TIMEOUT_SECONDS``, default 15). A timeout is a
  failure, never evidence of absence.
- **Validation.** Results are checked against the contract before they reach
  the API: entity categories are valid, normalized names are nonempty, and a
  Provider may report at most one entity per normalized key — colliding
  reports are rejected together while other usable reports survive.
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
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from importlib.metadata import entry_points
from typing import Literal

from para_dashboard.provider import (
    PROVIDER_ENTRY_POINT_GROUP,
    Category,
    Provider,
    ProviderContractError,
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


class _ContractViolation(Exception):
    """A Provider result violates the contract in a way that cannot be scoped
    to one entity, so the whole read fails as a contract error."""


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
