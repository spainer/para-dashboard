"""HTTP-boundary tests for the one-container web surface (issue #29).

The bundled container serves the built SPA and the versioned API from one
Litestar port: ``PARA_WEB_DIST`` points at the frontend build (``index.html``
plus ``assets/``), and the app serves it on the API's port. The SPA fallback
matches before the API 404 handler but never swallows API paths, so unknown
``/api`` paths keep returning the documented problem 404 (ADR 0001). Without
``PARA_WEB_DIST`` the app stays backend-only — the development shape.
"""

from __future__ import annotations

import os
from pathlib import Path

import pytest
from litestar.testing import TestClient

from para_dashboard.app import create_app
from para_dashboard.web import WEB_DIST_ENV_VAR, WebDistConfigError

#: The app shell the fixture build serves, and the two hashed assets that
#: mirror a real ``npm run build`` output (``index.html`` + ``assets/``).
INDEX_BODY = (
    '<!doctype html><html lang="en"><body><div id="app"></div></body></html>'
)
JS_BODY = "console.log('para-dashboard');\n"
CSS_BODY = "body{margin:0}\n"


@pytest.fixture
def web_dist(tmp_path: Path) -> Path:
    """A minimal frontend build directory: the shell plus two assets."""
    dist = tmp_path / "dist"
    (dist / "assets").mkdir(parents=True)
    (dist / "index.html").write_text(INDEX_BODY, encoding="utf-8")
    (dist / "assets" / "index-abc123.js").write_text(JS_BODY, encoding="utf-8")
    (dist / "assets" / "index-abc123.css").write_text(CSS_BODY, encoding="utf-8")
    return dist


def _app(monkeypatch: pytest.MonkeyPatch, dist: Path | None) -> TestClient:
    """The app with ``PARA_WEB_DIST`` set to ``dist`` (``None``: unset)."""
    if dist is None:
        monkeypatch.delenv(WEB_DIST_ENV_VAR, raising=False)
    else:
        monkeypatch.setenv(WEB_DIST_ENV_VAR, str(dist))
    return TestClient(create_app())


@pytest.mark.parametrize(
    "value",
    [
        pytest.param("", id="empty"),
        pytest.param("   ", id="blank"),
        pytest.param(str(Path("/nonexistent/para-web-dist")), id="missing"),
    ],
)
def test_invalid_web_dist_fails_startup(
    monkeypatch: pytest.MonkeyPatch, value: str
) -> None:
    """A misconfigured ``PARA_WEB_DIST`` never serves traffic."""
    monkeypatch.setenv(WEB_DIST_ENV_VAR, value)
    with pytest.raises(WebDistConfigError) as excinfo:
        create_app()
    assert WEB_DIST_ENV_VAR in str(excinfo.value)


def test_web_dist_without_index_fails_startup(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    """The dist directory must be a frontend build: ``index.html`` required."""
    empty_dir = tmp_path / "no-index"
    empty_dir.mkdir()
    monkeypatch.setenv(WEB_DIST_ENV_VAR, str(empty_dir))
    with pytest.raises(WebDistConfigError) as excinfo:
        create_app()
    assert "index.html" in str(excinfo.value)


def test_web_dist_pointing_at_a_file_fails_startup(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    """A file is not a dist directory."""
    not_a_dir = tmp_path / "index.html"
    not_a_dir.write_text("<html></html>", encoding="utf-8")
    monkeypatch.setenv(WEB_DIST_ENV_VAR, str(not_a_dir))
    with pytest.raises(WebDistConfigError):
        create_app()


def test_blank_web_dist_reports_the_empty_setting(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Whitespace-only is the empty setting, with the actionable message."""
    monkeypatch.setenv(WEB_DIST_ENV_VAR, "   ")
    with pytest.raises(WebDistConfigError) as excinfo:
        create_app()
    assert "set but empty" in str(excinfo.value)


def test_without_web_dist_the_app_stays_api_only(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Unset ``PARA_WEB_DIST``: the API serves, every other path is a 404.

    This is the development shape (Vite serves the SPA in front of the
    backend); the container surface must not leak into it.
    """
    with _app(monkeypatch, None) as client:
        entities = client.get("/api/v1/entities")
        root = client.get("/")
        spa_route = client.get("/projects")

    assert entities.status_code == 200
    assert root.status_code == 404
    assert root.json()["code"] == "route_not_found"
    assert spa_route.status_code == 404
    assert spa_route.json()["code"] == "route_not_found"


def test_root_serves_the_built_index(
    monkeypatch: pytest.MonkeyPatch, web_dist: Path
) -> None:
    """GET / returns the built app shell, never cached."""
    with _app(monkeypatch, web_dist) as client:
        response = client.get("/")

    assert response.status_code == 200
    assert response.headers["content-type"].startswith("text/html")
    assert response.headers["cache-control"] == "no-store"
    assert response.text == INDEX_BODY


def test_spa_routes_fall_back_to_the_index(
    monkeypatch: pytest.MonkeyPatch, web_dist: Path
) -> None:
    """Application routes the API does not know get the app shell."""
    with _app(monkeypatch, web_dist) as client:
        for url in ("/projects", "/areas/health", "/deep/nested/route"):
            response = client.get(url)
            assert response.status_code == 200, url
            assert response.text == INDEX_BODY, url


def test_built_assets_are_served_with_their_bytes(
    monkeypatch: pytest.MonkeyPatch, web_dist: Path
) -> None:
    """Hashed build assets are served by exact path with their content."""
    with _app(monkeypatch, web_dist) as client:
        js = client.get("/assets/index-abc123.js")
        css = client.get("/assets/index-abc123.css")

    assert js.status_code == 200
    assert js.headers["content-type"].startswith("text/javascript")
    assert js.headers["cache-control"] == "no-store"
    assert js.text == JS_BODY
    assert css.status_code == 200
    assert css.headers["content-type"].startswith("text/css")
    assert css.text == CSS_BODY


def test_unknown_api_paths_keep_the_problem_404_with_the_spa_enabled(
    monkeypatch: pytest.MonkeyPatch, web_dist: Path
) -> None:
    """The SPA fallback never swallows API paths (ADR 0001)."""
    with _app(monkeypatch, web_dist) as client:
        unknown = client.get("/api/v1/nope")
        bare = client.get("/api")

    for response in (unknown, bare):
        assert response.status_code == 404
        assert response.headers["content-type"].startswith(
            "application/problem+json"
        )
        assert response.headers["cache-control"] == "no-store"
        assert response.json()["code"] == "route_not_found"


def test_the_api_prefix_matches_exactly_so_app_routes_stay_with_the_spa(
    monkeypatch: pytest.MonkeyPatch, web_dist: Path
) -> None:
    """``/apiary`` is an application route, not an API route (README rule)."""
    with _app(monkeypatch, web_dist) as client:
        prefix_lookalike = client.get("/apiary")
        nested_lookalike = client.get("/apiary/deep")

    assert prefix_lookalike.status_code == 200
    assert prefix_lookalike.text == INDEX_BODY
    assert nested_lookalike.status_code == 200
    assert nested_lookalike.text == INDEX_BODY


def test_files_outside_the_dist_are_never_served(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, web_dist: Path
) -> None:
    """Traversal and escaping symlinks fall back to the shell, never bytes.

    Only regular files that resolve inside the dist directory are served;
    everything else gets the app shell, so no request can read outside the
    build.
    """
    secret = tmp_path / "secret.txt"
    secret.write_text("TOP SECRET", encoding="utf-8")
    os.symlink(secret, web_dist / "assets" / "leak.js")

    with _app(monkeypatch, web_dist) as client:
        symlinked = client.get("/assets/leak.js")
        traversed = client.get("/..%2Fsecret.txt")

    for response in (symlinked, traversed):
        assert response.status_code == 200
        assert "TOP SECRET" not in response.text
        assert response.text == INDEX_BODY


def test_openapi_endpoints_still_resolve_with_the_spa_enabled(
    monkeypatch: pytest.MonkeyPatch, web_dist: Path
) -> None:
    """The catch-all must not shadow the framework's static schema routes."""
    with _app(monkeypatch, web_dist) as client:
        schema = client.get("/schema/openapi.json")

    assert schema.status_code == 200
    assert schema.headers["content-type"].startswith("application/vnd.oai.openapi")
