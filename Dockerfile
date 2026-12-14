# syntax=docker/dockerfile:1
#
# One private ARM64 container for the PARA dashboard (issue #29, parent
# spec #17): the built frontend and the Litestar backend — with the bundled
# File and Markdown provider plugins — served from a single port.
#
# Built for linux/arm64 (Apple Silicon) and meant to run behind the
# owner's private same-origin reverse proxy on a trusted network (for
# example WireGuard): the app port is never exposed directly. Runtime
# secrets (PARA_PROVIDERS) and the read-only PARA mounts are deployment
# configuration — see README "Run as one private container".
#
# Build: docker build --platform linux/arm64 -t para-dashboard:local .
# Run:   see the README section above.

# ---- Stage 1: the frontend build ------------------------------------------------
FROM node:22-bookworm AS web-build
WORKDIR /build/frontend
COPY frontend/package.json frontend/package-lock.json ./
RUN npm ci
COPY frontend/ ./
# npm run build = vite build && vue-tsc type-check -> /build/frontend/dist
RUN npm run build

# ---- Stage 2: the Python environment (locked, no dev dependencies) --------------
FROM python:3.14-slim-bookworm AS py-build
# uv reads backend/uv.lock; pinned to the version verified with the lock.
# Installed from PyPI rather than copied from the uv image: the wheel is
# built for this very base image, so no foreign-binary mismatch.
RUN pip install --no-cache-dir uv==0.12.9
ENV UV_LINK_MODE=copy \
    UV_PYTHON_DOWNLOADS=never \
    UV_COMPILE_BYTECODE=1
WORKDIR /build
COPY backend/ backend/
COPY providers/file providers/file
COPY providers/markdown providers/markdown
# The venv is built at the exact path the runtime stage carries it to, so
# the console scripts' shebangs (absolute paths) stay valid after the copy.
# The backend installs non-editable, so the venv is self-contained.
ENV UV_PROJECT_ENVIRONMENT=/opt/venv
# The runtime environment: the backend from the lock without dev
# dependencies, plus the two bundled provider plugins. The Task provider is
# test-only and stays out of the image; the plugins register through the
# para_dashboard.providers entry-point group exactly as a deployment loads
# them.
# --frozen: install strictly from the committed uv.lock. Without it, uv's
# lock validation reads every editable path source in backend's
# [tool.uv.sources] — including the dev-only providers this stage
# deliberately leaves out of the build context (providers/sample,
# providers/task) — and fails on the first missing one. The lock is the
# image's source of truth regardless; keep it committed in sync with
# backend/pyproject.toml.
RUN uv sync --project backend --no-dev --no-editable --frozen \
    && uv pip install --python /opt/venv/bin/python \
        providers/file \
        providers/markdown

# ---- Stage 3: the runtime --------------------------------------------------------
FROM python:3.14-slim-bookworm AS runtime
# Logs stream unbuffered to stdout for the proxy in front.
ENV PYTHONUNBUFFERED=1
# The built frontend the app serves on the API's port (issue #29).
ENV PARA_WEB_DIST=/app/web/dist
WORKDIR /app
COPY --from=py-build /opt/venv /opt/venv
COPY --from=web-build /build/frontend/dist /app/web/dist
# Run as a non-root user: the image carries no credentials of its own
# (Providers come from the environment at runtime), and the PARA mounts
# are read-only.
RUN useradd --create-home --uid 10001 dashboard
USER dashboard
EXPOSE 8000
# One port serves the SPA and the versioned API. It listens on all
# container interfaces so the private network can reach it; exposure is
# controlled by the port mapping and the owner's reverse proxy — never
# publish this port to the public internet.
CMD ["/opt/venv/bin/uvicorn", "para_dashboard.app:create_app", "--factory", \
     "--host", "0.0.0.0", "--port", "8000"]
