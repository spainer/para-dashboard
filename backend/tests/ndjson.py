"""Shared NDJSON stream helper for the API boundary tests."""

from __future__ import annotations

import json
from typing import Any


def ndjson_lines(text: str) -> list[dict[str, Any]]:
    """Parse an NDJSON body, asserting every line ends with LF."""
    assert text.endswith("\n"), "every stream line ends with LF"
    return [json.loads(line) for line in text.splitlines()]
