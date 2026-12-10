"""HTTP-boundary tests for the versioned v1 REST API (docs/openapi.yaml)."""

from __future__ import annotations

import json

from litestar.testing import TestClient

from para_dashboard.app import create_app


def test_list_entities_streams_zero_provider_success() -> None:
    """With no Providers configured, the stream is start + end with success."""
    with TestClient(create_app()) as client:
        response = client.get("/api/v1/entities")

    assert response.status_code == 200
    assert response.headers["cache-control"] == "no-store"
    assert response.headers["content-type"].startswith("application/x-ndjson")
    assert response.text.endswith("\n")

    lines = [json.loads(line) for line in response.text.splitlines()]
    assert lines == [
        {"type": "start", "providers": []},
        {"type": "end", "status": "success"},
    ]


def test_provider_filter_empty_value_is_invalid() -> None:
    """An empty providerId filter is invalid, per the REST contract."""
    with TestClient(create_app()) as client:
        response = client.get("/api/v1/entities?providerId=")

    assert response.status_code == 400
    assert response.headers["cache-control"] == "no-store"
    assert response.headers["content-type"].startswith("application/problem+json")

    problem = response.json()
    assert problem["type"] == "about:blank"
    assert problem["title"] == "Bad Request"
    assert problem["status"] == 400
    assert problem["code"] == "invalid_request"
    assert problem["detail"]


def test_provider_filter_repeated_values_are_invalid() -> None:
    """A repeated providerId filter is invalid, even when values match."""
    with TestClient(create_app()) as client:
        response = client.get("/api/v1/entities?providerId=obsidian&providerId=obsidian")

    assert response.status_code == 400
    assert response.headers["cache-control"] == "no-store"

    problem = response.json()
    assert problem["status"] == 400
    assert problem["code"] == "invalid_request"
    assert problem["detail"]


def test_provider_filter_unknown_provider_is_not_found() -> None:
    """No Provider is configured, so any single providerId filter is unknown."""
    with TestClient(create_app()) as client:
        response = client.get("/api/v1/entities?providerId=obsidian")

    assert response.status_code == 404
    assert response.headers["cache-control"] == "no-store"
    assert response.headers["content-type"].startswith("application/problem+json")

    problem = response.json()
    assert problem["type"] == "about:blank"
    assert problem["title"] == "Not Found"
    assert problem["status"] == 404
    assert problem["code"] == "provider_not_found"
    assert problem["detail"]