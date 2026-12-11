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
- ``slow``: enumerates only after a long wait, to exercise read timeouts.
- ``broken``: the factory itself fails, to exercise activation isolation.
- ``blank-name`` / ``bad-category``: results the dashboard cannot represent,
  to exercise contract-violation handling.

The contract declarations below mirror ``docs/provider-interface.md`` (the
oracle). A plugin is an independent distribution, so it carries its own copy
rather than importing the dashboard package.

Item reads (entity contents, notes, file downloads) belong to later slices
(#23–#25); they fail loudly here rather than returning fabricated data.
"""

from __future__ import annotations

import asyncio
from dataclasses import dataclass

# --------------------------------------------------------------------------
# Contract declarations mirrored from docs/provider-interface.md. Only the
# enumeration shapes this slice needs are copied; the rest arrive with the
# contents slices.
# --------------------------------------------------------------------------


@dataclass(frozen=True, kw_only=True)
class EntityIssue:
    entity: tuple[str, str]  # (category, entity name)
    kind: str = "read_failed"  # "read_failed" | "contract_error"


@dataclass(frozen=True, kw_only=True)
class EntityList:
    entities: tuple[tuple[str, str], ...] = ()  # (category, entity name) pairs
    issues: tuple[EntityIssue, ...] = ()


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
}

#: The variants the factory accepts. ``broken`` fails before any instance
#: exists, so it is not in the data map.
_VARIANTS = frozenset(_VARIANT_DATA) | {"broken"}


class SampleProvider:
    """One deterministic sample Provider instance."""

    def __init__(self, variant: str) -> None:
        self._variant = variant
        self.closed = False

    @property
    def source_app_name(self) -> str:
        return "PARA Sample"

    @property
    def capabilities(self) -> frozenset[str]:
        return frozenset({"files", "notes", "tasks"})

    async def list_entities(self) -> EntityList:
        if self._variant == "slow":
            # The dashboard's per-Provider read timeout cancels this wait;
            # a deployment without a timeout waits an hour on purpose.
            await asyncio.sleep(3600)
        entities, issues = _VARIANT_DATA[self._variant]
        return EntityList(entities=entities, issues=issues)

    async def read_entity(self, entity: tuple[str, str]) -> None:
        raise RuntimeError(
            "item reads belong to later slices (#23-#25); "
            "the sample Provider does not serve them"
        )

    async def read_note(
        self, entity: tuple[str, str], relative_path: str
    ) -> str | None:
        raise RuntimeError(
            "item reads belong to later slices (#23-#25); "
            "the sample Provider does not serve them"
        )

    def open_file(
        self, entity: tuple[str, str], relative_path: str
    ) -> None:
        raise RuntimeError(
            "item reads belong to later slices (#23-#25); "
            "the sample Provider does not serve them"
        )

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
