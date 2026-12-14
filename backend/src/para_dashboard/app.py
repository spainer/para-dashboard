"""Application factory for the PARA dashboard backend."""

from __future__ import annotations

import os

from litestar import Litestar, Router

from para_dashboard.api.errors import API_EXCEPTION_HANDLERS
from para_dashboard.api.v1 import v1_router
from para_dashboard.runtime import (
    PROVIDERS_ENV_VAR,
    TIMEOUT_ENV_VAR,
    ProviderRuntime,
    parse_provider_records,
    parse_timeout_seconds,
)
from para_dashboard.web import WEB_DIST_ENV_VAR, build_web_router, parse_web_dist


async def _activate_providers(app: Litestar) -> None:
    """Activate every configured Provider at startup, before the first
    request (issue #22; wayfinder #10: configuration applies on restart)."""
    await app.state["provider_runtime"].activate()


async def _close_providers(app: Litestar) -> None:
    """Close every initialized Provider instance at shutdown."""
    await app.state["provider_runtime"].aclose()


def create_app() -> Litestar:
    """Build the Litestar application.

    The deployment configuration (``PARA_PROVIDERS``,
    ``PARA_PROVIDER_TIMEOUT_SECONDS`` and ``PARA_WEB_DIST``) is read here:
    invalid configuration raises and fails startup, so a broken deployment
    never serves traffic. The Providers themselves activate at app startup
    and close at shutdown.
    """
    runtime = ProviderRuntime(
        parse_provider_records(os.environ.get(PROVIDERS_ENV_VAR)),
        timeout_seconds=parse_timeout_seconds(os.environ.get(TIMEOUT_ENV_VAR)),
    )
    route_handlers: list[Router] = [v1_router]
    web_dist = parse_web_dist(os.environ.get(WEB_DIST_ENV_VAR))
    if web_dist is not None:
        # The one-container deployment (issue #29): serve the built SPA on
        # the API's port. Unset keeps the development shape — API only.
        route_handlers.append(build_web_router(web_dist))
    return Litestar(
        route_handlers=route_handlers,
        exception_handlers=API_EXCEPTION_HANDLERS,
        state={"provider_runtime": runtime},
        on_startup=[_activate_providers],
        on_shutdown=[_close_providers],
    )
