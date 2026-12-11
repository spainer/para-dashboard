"""HTTP-boundary support tests for canonical reference encoding.

The oracle is the ``info.description`` block of ``docs/openapi.yaml``: each
URL segment derived from a normalized name, Provider ID, or relative path
segment leaves ``[A-Za-z0-9._-]+`` as-is except ``.`` and ``..``; otherwise it
uses ``~`` followed by unpadded base64url of the exact UTF-8 bytes. A relative
path splits on ``/`` and encodes every segment separately, preserving the
separators.
"""

from __future__ import annotations

import pytest

from para_dashboard.api.references import (
    InvalidReferenceError,
    decode_relative_path,
    decode_segment,
    encode_relative_path,
    encode_segment,
)


def test_safe_segments_are_left_as_is() -> None:
    assert encode_segment("Travel") == "Travel"
    assert encode_segment("travel-planner_2.0") == "travel-planner_2.0"
    # Only "." and ".." are excluded from the as-is rule.
    assert encode_segment("...") == "..."


def test_dot_segments_are_encoded() -> None:
    assert encode_segment(".") == "~Lg"
    assert encode_segment("..") == "~Li4"


def test_unsafe_segments_use_tilde_and_unpadded_base64url() -> None:
    assert encode_segment("Café") == "~Q2Fmw6k"
    assert encode_segment("straße") == "~c3RyYcOfZQ"
    assert encode_segment("Travel Planner") == "~VHJhdmVsIFBsYW5uZXI"
    # The prefix is reserved: a raw value starting with "~" also uses the
    # encoded form.
    assert encode_segment("~x") == "~fng"


def test_segment_round_trip() -> None:
    for value in [
        "Travel",
        "Café",
        "straße",
        ".",
        "..",
        "~x",
        "a/b",
        "",
        "Travel Planner",
    ]:
        assert decode_segment(encode_segment(value)) == value


def test_decode_rejects_literal_dot_segments() -> None:
    # "." and ".." are reserved in literal form and never canonical there.
    with pytest.raises(InvalidReferenceError):
        decode_segment(".")
    with pytest.raises(InvalidReferenceError):
        decode_segment("..")


def test_decode_accepts_encoded_dot_segments() -> None:
    assert decode_segment("~Lg") == "."
    assert decode_segment("~Li4") == ".."


@pytest.mark.parametrize(
    "segment",
    [
        "~!!",  # characters outside the base64url alphabet
        "~YQ==",  # padding is not canonical
        "~Y",  # length one more than a multiple of four
        "~A",
        "~_w",  # valid base64url, invalid UTF-8
        "~9=9",  # embedded padding
    ],
)
def test_decode_rejects_malformed_encoded_segments(segment: str) -> None:
    with pytest.raises(InvalidReferenceError):
        decode_segment(segment)


def test_relative_paths_encode_each_segment_and_preserve_separators() -> None:
    assert encode_relative_path("Flights/Ticket.pdf") == "Flights/Ticket.pdf"
    # Safe segments stay as-is; an unsafe segment is encoded in place.
    assert encode_relative_path("Notes/Café.md") == "Notes/~Q2Fmw6kubWQ"


def test_relative_path_round_trip() -> None:
    for path in [
        "a.txt",
        "Flights/Ticket.pdf",
        "Notes/Weekly.md",
        "a/./b",
        "é/ü/note.md",
        "x~y/z",
    ]:
        assert decode_relative_path(encode_relative_path(path)) == path


def test_decode_relative_path_rejects_empty_segments() -> None:
    with pytest.raises(InvalidReferenceError):
        decode_relative_path("a//b")
    with pytest.raises(InvalidReferenceError):
        decode_relative_path("a/")
    with pytest.raises(InvalidReferenceError):
        decode_relative_path("")
    with pytest.raises(InvalidReferenceError):
        decode_relative_path("~")  # encodes the empty value
    with pytest.raises(InvalidReferenceError):
        decode_relative_path("a/~")


def test_decode_relative_path_rejects_segments_carrying_separators() -> None:
    # Separators are structural and preserved between segments, never encoded
    # inside one; "~YS9i" decodes to "a/b", which is not canonical here.
    with pytest.raises(InvalidReferenceError):
        decode_relative_path("~YS9i")


def test_encode_rejects_empty_path_segments() -> None:
    # A relative path is nonempty, slash-delimited segments; an empty segment
    # is invalid input the encoder must not paper over.
    with pytest.raises(InvalidReferenceError):
        encode_relative_path("")
    with pytest.raises(InvalidReferenceError):
        encode_relative_path("a//b")