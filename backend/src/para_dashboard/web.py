"""The built frontend served from the backend's own port (issue #29).

The one-container deployment (parent spec #17) bundles the built SPA with
the Litestar backend: ``PARA_WEB_DIST`` names the frontend build directory
(the output of ``npm run build`` in ``frontend/``: ``index.html`` plus
``assets/``), and the app serves it on the same port as the versioned API.

The web surface follows the development contract the reverse-proxy rules
document (README: "Fallback mode: one development domain"): the exact
``/api`` and ``/api/*`` prefixes belong to the API, and everything else —
including prefixes like ``/apiary`` — belongs to the SPA. Unknown API paths
therefore keep returning the documented problem 404 instead of the app
shell (ADR 0001); the SPA fallback matches before that handler but never
swallows API paths.

Without ``PARA_WEB_DIST`` the app serves only the API — the shape the
development stack runs, with Vite serving the SPA in front of it.
"""

from __future__ import annotations

import mimetypes
from pathlib import Path

from litestar import Response, Router, get
from litestar.exceptions import NotFoundException
from litestar.params import FromPath

#: The deployment environment variable naming the built frontend directory.
#: Unset: the app serves only the API (the development shape).
WEB_DIST_ENV_VAR = "PARA_WEB_DIST"


class WebDistConfigError(ValueError):
    """The configured web dist directory is invalid; startup fails."""


def parse_web_dist(raw: str | None) -> Path | None:
    """Validate the ``PARA_WEB_DIST`` deployment setting.

    ``None`` (the variable unset) keeps the app backend-only. A set value
    must name a directory holding a frontend build — one with an
    ``index.html`` — so a broken deployment fails startup with an actionable
    message instead of silently serving nothing.
    """
    if raw is None:
        return None
    if not raw.strip():
        # Whitespace-only counts as the empty setting: the actionable
        # message beats "not a directory" for a value that carries no path.
        raise WebDistConfigError(
            f"{WEB_DIST_ENV_VAR} is set but empty; unset it to serve only "
            "the API, or point it at the built frontend directory."
        )
    dist = Path(raw)
    if not dist.is_dir():
        raise WebDistConfigError(
            f"{WEB_DIST_ENV_VAR} must be a directory holding the built "
            f"frontend, but {raw!r} is not a directory."
        )
    if not (dist / "index.html").is_file():
        raise WebDistConfigError(
            f"{WEB_DIST_ENV_VAR} points at {raw!r}, which has no "
            "index.html; point it at the frontend build directory (the "
            "output of `npm run build` in frontend/)."
        )
    return dist


#: Web responses are never cached: the app shell must revalidate on every
#: navigation so a redeploy takes effect immediately (the API's posture).
_NO_STORE = {"Cache-Control": "no-store"}


def _media_type_for(name: str) -> str:
    """The media type of a built asset, by filename extension."""
    media_type, _ = mimetypes.guess_type(name)
    return media_type or "application/octet-stream"


def build_web_router(dist: Path) -> Router:
    """The router serving the built frontend at ``dist``.

    Two handlers cover the web surface:

    - ``GET /`` serves the app shell (``index.html``).
    - ``GET /{path}`` serves a built asset by exact path when it resolves
      to a regular file inside ``dist`` — nothing outside the build is ever
      readable, traversal attempts and escaping symlinks included — and
      otherwise serves the app shell, so SPA routes work. The exact
      ``/api`` and ``/api/*`` prefixes raise ``NotFoundException`` instead,
      keeping the documented problem 404 for unknown API paths (ADR 0001);
      prefixes like ``/apiary`` stay with the SPA.

    The deployment reads ``PARA_WEB_DIST`` once at startup; the dist
    directory is the immutable build the image carries.
    """
    dist_root = dist.resolve()

    def _index_response() -> Response:
        return Response(
            content=(dist_root / "index.html").read_bytes(),
            media_type="text/html",
            headers=dict(_NO_STORE),
        )

    def _asset_response(path: str) -> Response | None:
        """Serve ``path`` when it is a regular file inside ``dist``."""
        if "\0" in path:
            return None
        candidate = (dist_root / path.lstrip("/")).resolve()
        if not candidate.is_relative_to(dist_root) or not candidate.is_file():
            return None
        return Response(
            content=candidate.read_bytes(),
            media_type=_media_type_for(candidate.name),
            headers=dict(_NO_STORE),
        )

    @get("/", name="spa_index", include_in_schema=False)
    async def spa_index() -> Response:
        """The app shell at the root."""
        return _index_response()

    @get("/{path:path}", name="spa_fallback", include_in_schema=False)
    async def spa_fallback(path: FromPath[str]) -> Response:
        """Built assets by exact path; the app shell for SPA routes."""
        if path == "/api" or path.startswith("/api/"):
            # The API namespace belongs to /api/v1: unknown API paths keep
            # the documented problem 404 instead of the app shell.
            raise NotFoundException()
        return _asset_response(path) or _index_response()

    return Router(path="", route_handlers=[spa_index, spa_fallback])
