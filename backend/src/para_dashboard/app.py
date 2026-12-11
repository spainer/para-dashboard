"""Application factory for the PARA dashboard backend."""

from __future__ import annotations

from litestar import Litestar

from para_dashboard.api.errors import API_EXCEPTION_HANDLERS
from para_dashboard.api.v1 import v1_router


def create_app() -> Litestar:
    """Build the Litestar application."""
    return Litestar(route_handlers=[v1_router], exception_handlers=API_EXCEPTION_HANDLERS)
