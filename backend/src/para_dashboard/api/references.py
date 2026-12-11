"""Canonical reference encoding for v1 REST URL segments.

The oracle is the ``info.description`` block of ``docs/openapi.yaml``: each
URL segment derived from a normalized name, Provider ID, or relative path
segment leaves ``[A-Za-z0-9._-]+`` as-is except ``.`` and ``..``; otherwise it
uses ``~`` followed by unpadded base64url of the exact UTF-8 bytes. The prefix
is reserved, so a raw value starting with ``~`` also uses the encoded form.
Relative paths split on ``/`` and encode every segment separately, preserving
the separators.
"""

from __future__ import annotations

import base64
import binascii
import re

_SAFE_SEGMENT = re.compile(r"[A-Za-z0-9._-]+")
_B64URL_CHARS = re.compile(r"[A-Za-z0-9_-]+")
_URLSAFE_TO_STANDARD = str.maketrans("-_", "+/")


class InvalidReferenceError(ValueError):
    """A URL segment or relative path is not a valid canonical reference."""


def encode_segment(value: str) -> str:
    """Canonically encode one URL segment (an entity name, Provider ID, or
    single relative path segment)."""
    if _SAFE_SEGMENT.fullmatch(value) and value not in (".", ".."):
        return value
    encoded = base64.urlsafe_b64encode(value.encode("utf-8")).decode("ascii")
    return "~" + encoded.rstrip("=")


def decode_segment(segment: str) -> str:
    """Decode one canonical URL segment.

    Raises :class:`InvalidReferenceError` for a reserved literal ``.``/``..``
    segment or a malformed ``~``-encoded segment; callers translate that into
    the contract's ``invalid_request`` 400.
    """
    if not segment.startswith("~"):
        if segment in (".", ".."):
            raise InvalidReferenceError(f"reserved literal segment: {segment!r}")
        return segment
    rest = segment[1:]
    if rest == "":
        return ""
    if not _B64URL_CHARS.fullmatch(rest) or len(rest) % 4 == 1:
        raise InvalidReferenceError(f"malformed encoded segment: {segment!r}")
    padded = rest + "=" * (-len(rest) % 4)
    try:
        data = base64.b64decode(padded.translate(_URLSAFE_TO_STANDARD), validate=True)
    except (binascii.Error, ValueError) as exc:
        raise InvalidReferenceError(f"malformed encoded segment: {segment!r}") from exc
    try:
        return data.decode("utf-8")
    except UnicodeDecodeError as exc:
        raise InvalidReferenceError(f"invalid UTF-8 in segment: {segment!r}") from exc


def encode_relative_path(path: str) -> str:
    """Canonically encode a relative path: every ``/``-separated segment is
    encoded separately and the separators are preserved."""
    segments = path.split("/")
    encoded = []
    for segment in segments:
        if segment == "":
            raise InvalidReferenceError("relative path has an empty segment")
        encoded.append(encode_segment(segment))
    return "/".join(encoded)


def decode_relative_path(captured: str) -> str:
    """Decode a captured ``relativePath`` (one or more slash-delimited,
    canonically encoded segments) back to the original path.

    Raises :class:`InvalidReferenceError` for any malformed segment, an empty
    segment, or a decoded value carrying a ``/``: separators are structural and
    preserved between segments, never encoded inside one.
    """
    decoded = []
    for segment in captured.split("/"):
        value = decode_segment(segment)
        if value == "" or "/" in value:
            raise InvalidReferenceError(f"invalid relative path segment: {segment!r}")
        decoded.append(value)
    return "/".join(decoded)
