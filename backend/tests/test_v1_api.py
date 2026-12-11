"""HTTP-boundary tests for the versioned v1 REST API (docs/openapi.yaml)."""

from __future__ import annotations

import pytest
from litestar import Litestar, Response, get
from litestar.testing import TestClient

from ndjson import ndjson_lines
from para_dashboard.api.errors import API_EXCEPTION_HANDLERS
from para_dashboard.app import create_app


def _get_problem(url: str) -> Response:
    """GET url and assert the response is a contract-shaped problem error."""
    with TestClient(create_app()) as client:
        response = client.get(url)

    assert response.headers["cache-control"] == "no-store"
    assert response.headers["content-type"].startswith("application/problem+json")
    return response


def test_list_entities_streams_zero_provider_success() -> None:
    """With no Providers configured, the stream is start + end with success."""
    with TestClient(create_app()) as client:
        response = client.get("/api/v1/entities")

    assert response.status_code == 200
    assert response.headers["cache-control"] == "no-store"
    assert response.headers["content-type"].startswith("application/x-ndjson")

    lines = ndjson_lines(response.text)
    assert lines == [
        {"type": "start", "providers": []},
        {"type": "end", "status": "success"},
    ]


def test_provider_filter_empty_value_is_invalid() -> None:
    """An empty providerId filter is invalid, per the REST contract."""
    response = _get_problem("/api/v1/entities?providerId=")

    assert response.status_code == 400
    problem = response.json()
    assert problem["type"] == "about:blank"
    assert problem["title"] == "Bad Request"
    assert problem["status"] == 400
    assert problem["code"] == "invalid_request"
    assert problem["detail"]


def test_provider_filter_repeated_values_are_invalid() -> None:
    """A repeated providerId filter is invalid, even when values match."""
    response = _get_problem(
        "/api/v1/entities?providerId=obsidian&providerId=obsidian"
    )

    assert response.status_code == 400
    problem = response.json()
    assert problem["status"] == 400
    assert problem["code"] == "invalid_request"
    assert problem["detail"]


def test_provider_filter_unknown_provider_is_not_found() -> None:
    """No Provider is configured, so any single providerId filter is unknown."""
    response = _get_problem("/api/v1/entities?providerId=obsidian")

    assert response.status_code == 404
    problem = response.json()
    assert problem["type"] == "about:blank"
    assert problem["title"] == "Not Found"
    assert problem["status"] == 404
    assert problem["code"] == "provider_not_found"
    assert problem["detail"]


def test_read_entity_streams_zero_provider_absent() -> None:
    """With no Providers configured, a contents read ends with ``absent``."""
    with TestClient(create_app()) as client:
        for category in ("projects", "areas", "resources", "archives"):
            response = client.get(f"/api/v1/{category}/Travel")

            assert response.status_code == 200
            assert response.headers["cache-control"] == "no-store"
            assert response.headers["content-type"].startswith("application/x-ndjson")
            lines = ndjson_lines(response.text)
            assert lines == [
                {"type": "start", "providers": []},
                {"type": "end", "status": "absent"},
            ]


def test_read_entity_accepts_canonically_encoded_refs() -> None:
    """entityRef is the canonical encoding of the entity name."""
    with TestClient(create_app()) as client:
        # "~Q2Fmw6k" is the canonical encoding of "Café".
        response = client.get("/api/v1/projects/~Q2Fmw6k")

    assert response.status_code == 200
    lines = ndjson_lines(response.text)
    assert lines[-1] == {"type": "end", "status": "absent"}


def test_invalid_category_is_invalid_request() -> None:
    """Only the four PARA categories are valid route parameters."""
    response = _get_problem("/api/v1/bogus/Travel")

    assert response.status_code == 400
    assert response.json()["code"] == "invalid_request"


@pytest.mark.parametrize("entity_ref", ["~!!", "~Y", "~YQ==", "~"])
def test_malformed_or_empty_entity_ref_is_invalid_request(entity_ref: str) -> None:
    """A malformed encoding or an empty normalized name is an invalid request."""
    response = _get_problem(f"/api/v1/projects/{entity_ref}")

    assert response.status_code == 400
    assert response.json()["code"] == "invalid_request"


def test_extra_segment_after_entities_is_invalid_category() -> None:
    """``/entities/extra`` matches the contents template with category
    ``entities``, which is not a PARA category."""
    response = _get_problem("/api/v1/entities/extra")

    assert response.status_code == 400
    assert response.json()["code"] == "invalid_request"


def test_contents_provider_filter_empty_value_is_invalid() -> None:
    response = _get_problem("/api/v1/projects/Travel?providerId=")

    assert response.status_code == 400
    assert response.json()["code"] == "invalid_request"


def test_contents_provider_filter_repeated_values_are_invalid() -> None:
    response = _get_problem(
        "/api/v1/projects/Travel?providerId=obsidian&providerId=obsidian"
    )

    assert response.status_code == 400
    assert response.json()["code"] == "invalid_request"


def test_contents_provider_filter_unknown_provider_is_not_found() -> None:
    response = _get_problem("/api/v1/projects/Travel?providerId=obsidian")

    assert response.status_code == 404
    assert response.json()["code"] == "provider_not_found"


def test_file_download_with_no_providers_is_provider_not_found() -> None:
    """No Provider is configured, so the owning Provider is unknown."""
    response = _get_problem(
        "/api/v1/projects/Travel/files/obsidian/Flights/Ticket.pdf"
    )

    assert response.status_code == 404
    problem = response.json()
    assert problem["title"] == "Not Found"
    assert problem["code"] == "provider_not_found"
    assert problem["detail"]


def test_file_download_accepts_encoded_provider_and_path_segments() -> None:
    """Encoded providerId and multi-segment relativePath validate, then the
    owning Provider is unknown."""
    response = _get_problem("/api/v1/projects/Travel/files/~Zm9v/a/b/c.txt")

    assert response.status_code == 404
    assert response.json()["code"] == "provider_not_found"


@pytest.mark.parametrize(
    "url",
    [
        "/api/v1/bogus/Travel/files/obsidian/a.pdf",  # category
        "/api/v1/projects/~!!/files/obsidian/a.pdf",  # entityRef
        "/api/v1/projects/Travel/files/~!!/a.pdf",  # providerId
        "/api/v1/projects/Travel/files/~/a.pdf",  # empty providerId
        "/api/v1/projects/Travel/files/obsidian/~!!",  # relativePath
    ],
)
def test_file_download_invalid_parameters_are_invalid_request(url: str) -> None:
    response = _get_problem(url)

    assert response.status_code == 400
    assert response.json()["code"] == "invalid_request"


def test_item_parameter_errors_precede_provider_lookup() -> None:
    """Invalid route parameters are reported even when the Provider is unknown."""
    response = _get_problem("/api/v1/bogus/Travel/files/obsidian/a.pdf")

    assert response.status_code == 400
    assert response.json()["code"] == "invalid_request"


def test_note_read_with_no_providers_is_provider_not_found() -> None:
    response = _get_problem("/api/v1/projects/Travel/notes/obsidian/Notes/Weekly.md")

    assert response.status_code == 404
    assert response.json()["code"] == "provider_not_found"


@pytest.mark.parametrize(
    "url",
    [
        "/api/v1/bogus/Travel/notes/obsidian/a.md",  # category
        "/api/v1/projects/~/notes/obsidian/a.md",  # entityRef
        "/api/v1/projects/Travel/notes/~Y/a.md",  # providerId
        "/api/v1/projects/Travel/notes/~/a.md",  # empty providerId
        "/api/v1/projects/Travel/notes/obsidian/~!!",  # relativePath
    ],
)
def test_note_read_invalid_parameters_are_invalid_request(url: str) -> None:
    response = _get_problem(url)

    assert response.status_code == 400
    assert response.json()["code"] == "invalid_request"


def test_unknown_api_route_returns_problem_404() -> None:
    """Undocumented /api/v1 paths return the documented problem 404 (ADR 0001)."""
    response = _get_problem("/api/v1/nope")

    assert response.status_code == 404
    problem = response.json()
    assert problem["type"] == "about:blank"
    assert problem["title"] == "Not Found"
    assert problem["status"] == 404
    assert problem["code"] == "route_not_found"
    assert problem["detail"]


def test_single_segment_api_path_is_route_not_found() -> None:
    response = _get_problem("/api/v1/projects")

    assert response.status_code == 404
    assert response.json()["code"] == "route_not_found"


def test_paths_outside_v1_are_api_404s() -> None:
    """The backend serves only /api/v1, so every 404 it produces is an API 404."""
    response = _get_problem("/api/nope")

    assert response.status_code == 404
    assert response.json()["code"] == "route_not_found"


def test_method_not_allowed_keeps_the_framework_default() -> None:
    """405 is not a documented Problem status, so it keeps the framework shape."""
    with TestClient(create_app()) as client:
        response = client.post("/api/v1/entities")

    assert response.status_code == 405
    assert not response.headers["content-type"].startswith("application/problem+json")


@get("/boom")
async def _boom_route() -> None:
    raise RuntimeError("secret exception text")


def test_unexpected_errors_return_internal_problem() -> None:
    """Unexpected failures return the documented problem 500, never exception
    text."""
    app = Litestar(route_handlers=[_boom_route], exception_handlers=API_EXCEPTION_HANDLERS)
    with TestClient(app) as client:
        response = client.get("/boom")

    assert response.status_code == 500
    assert response.headers["cache-control"] == "no-store"
    assert response.headers["content-type"].startswith("application/problem+json")
    problem = response.json()
    assert problem["type"] == "about:blank"
    assert problem["title"] == "Internal Server Error"
    assert problem["status"] == 500
    assert problem["code"] == "internal_error"
    assert problem["detail"]
    assert "secret" not in response.text
