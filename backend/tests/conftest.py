"""Shared pytest fixtures for the backend test suite.

Provider configuration and the web surface come from the deployment
environment, so every test starts from a clean slate: without
``PARA_PROVIDERS`` the app configures no Providers (the documented default
inactivity), and without ``PARA_WEB_DIST`` the app serves only the API (the
development shape). Provider-driven and container-driven tests set the
variables explicitly. This keeps the suite hermetic no matter what the
developer's shell exports (``./dev.sh`` sets a sample configuration).
"""

from __future__ import annotations

import pytest

from para_dashboard.runtime import PROVIDERS_ENV_VAR, TIMEOUT_ENV_VAR
from para_dashboard.web import WEB_DIST_ENV_VAR


@pytest.fixture(autouse=True)
def clean_deployment_environment(monkeypatch: pytest.MonkeyPatch) -> None:
    """Remove the deployment settings for the duration of a test."""
    monkeypatch.delenv(PROVIDERS_ENV_VAR, raising=False)
    monkeypatch.delenv(TIMEOUT_ENV_VAR, raising=False)
    monkeypatch.delenv(WEB_DIST_ENV_VAR, raising=False)
