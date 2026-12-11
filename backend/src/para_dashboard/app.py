"""Application factory for the PARA dashboard backend."""

from __future__ import annotations

import os

from litestar import Litestar

from para_dashboard.api.errors import API_EXCEPTION_HANDLERS
from para_dashboard.api.v1 import v1_router
from para_dashboard.runtime import (
    PROVIDERS_ENV_VAR,
    TIMEOUT_ENV_VAR,
    ProviderRuntime,
    parse_provider_records,
    parse_timeout_seconds,
)


async def _activate_providers(app: Litestar) -> None:
    """Activate every configured Provider at startup, before the first
    request (issue #22; wayfinder #10: configuration applies on restart)."""
    await app.state["provider_runtime"].activate()


async def _close_providers(app: Litestar) -> None:
    """Close every initialized Provider instance at shutdown."""
    await app.state["provider_runtime"].aclose()


def create_app() -> Litestar:
    """Build the Litestar application.

    The deployment Provider configuration (``PARA_PROVIDERS`` and
    ``PARA_PROVIDER_TIMEOUT_SECONDS``) is read here: invalid configuration
    raises :class:`~para_dashboard.runtime.ProviderConfigError` and fails
    startup, so a broken deployment never serves traffic. The Providers
    themselves activate at app startup and close at shutdown.
    """
    runtime = ProviderRuntime(
        parse_provider_records(os.environ.get(PROVIDERS_ENV_VAR)),
        timeout_seconds=parse_timeout_seconds(os.environ.get(TIMEOUT_ENV_VAR)),
    )
    return Litestar(
        route_handlers=[v1_router],
        exception_handlers=API_EXCEPTION_HANDLERS,
        state={"provider_runtime": runtime},
        on_startup=[_activate_providers],
        on_shutdown=[_close_providers],
    )
