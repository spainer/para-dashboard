# PARA Dashboard

A personal dashboard for the PARA method (Projects, Areas, Resources, Archives).
The backend is a [Litestar](https://litestar.dev) app serving a versioned REST
API; the frontend is a [Vue 3](https://vuejs.org) app built with
[Vite](https://vite.dev) and [Nuxt UI](https://ui.nuxt.com). See
[`GLOSSARY.md`](GLOSSARY.md) for the domain vocabulary and
[`docs/openapi.yaml`](docs/openapi.yaml) for the v1 REST contract.

The current milestone bootstraps both projects and implements the four
documented `/api/v1` routes in their zero-Provider slice. No Provider runtime
is configured yet, so `GET /api/v1/entities` legitimately streams a start line
with no Providers and an end line with `success`, contents reads end `absent`,
item reads report the owning Provider as unknown, and undocumented `/api/v1`
paths return the documented `route_not_found` problem 404.

## Repository layout

| Path        | Contents                                              |
| ----------- | ----------------------------------------------------- |
| `dev.sh`    | One-command dev launcher: both services, one action   |
| `backend/`  | Litestar app, uv-managed, package `para_dashboard`    |
| `frontend/` | Vue 3 + Nuxt UI + Vite app                            |
| `docs/`     | REST contract (`openapi.yaml`), agent and domain docs |
| `.github/`  | CI push checks: pytest, Vitest, Playwright            |

## Prerequisites

- [uv](https://docs.astral.sh/uv/) — the backend Python version is pinned to
  3.14 in `backend/.python-version`; uv picks it up automatically.
- Node.js `^20.19.0 || >=22.12.0` and npm — the range Vite 8 and Nuxt UI 4
  require.

## Starting the dashboard

One launcher starts both development services together:

```bash
./dev.sh
```

On a fresh clone the backend installs itself on the first `uv run`, but the
frontend dependencies need one explicit install first: `npm ci` in
`frontend/` (the launcher tells you if they are missing).

It runs the Litestar backend on `127.0.0.1:8000` and the Vite frontend on
`localhost:5173`, and supervises them as one unit:

- If either port is already in use, it fails before starting anything — it
  never switches ports and never stops the existing listener.
- If either service fails to start or exits unexpectedly, it reports which
  one, brings down the other service's whole process tree, and exits
  nonzero.
- Ctrl-C, SIGTERM, and OpenChamber's Stop clean up both process trees and
  release both ports.

The frontend calls the API with relative paths (`/api/v1/...`), and Vite
forwards the exact `/api` and `/api/*` paths to the backend without
rewriting path or query, so app and API are same-origin in the browser
(see [Dev wiring](#dev-wiring)). Only the frontend port needs to be
exposed; the backend stays on the workspace loopback.

### OpenChamber preview mode (default)

The repository ships a project action in [`.openchamber/project.json`](.openchamber/project.json)
that runs `./dev.sh` and opens `http://localhost:5173` in the OpenChamber
preview panel — the frontend address explicitly, so the API port is never
opened by accident. The first run asks you to trust the repository's
action once. The action is offered on macOS and Linux (`platforms` in
`project.json`), where the bash launcher runs natively; on Windows, run
`./dev.sh` from a terminal under WSL or Git Bash. Nothing else to
configure: the preview loads the Vite dev
server, and the Vite proxy makes `/api/*` same-origin.

### Fallback mode: one development domain

If you would rather not use the OpenChamber preview — for example to open
the dashboard in a regular browser at a stable development domain — run
your own reverse proxy in front of both services. The proxy must be able
to reach `127.0.0.1:8000` and `localhost:5173` on the workspace. Vite
listens on the `localhost` loopback, which some systems resolve to the
IPv6 address (`[::1]`); if your proxy pins one address family and
connections are refused, point it at the loopback address Vite actually
bound (for example, check with `ss -ltn | grep 5173`).

| Request                                              | Forward to               |
| ---------------------------------------------------- | ------------------------ |
| Exact `/api` and `/api/*`                            | `http://127.0.0.1:8000`  |
| Everything else, including the Vite HMR WebSocket    | `http://localhost:5173`  |

Rules that matter:

- Match the API on the exact `/api` prefix. Prefixes like `/apiary` are
  application routes, not API routes, and must stay with the SPA.
- Forward path and query unchanged.
- Forward WebSocket upgrades — Vite hot reload connects over a WebSocket
  on the same origin.
- Vite rejects `Host` headers it does not allow. Before `./dev.sh`, set
  the proxy's domain(s) in `PARA_DEV_ALLOWED_HOSTS` (comma-separated).
  Never set `allowedHosts: true` in `vite.config.ts`.

Caddy (`Caddyfile`):

```caddyfile
dashboard.dev {
    handle /api /api/* {
        reverse_proxy 127.0.0.1:8000
    }
    handle {
        reverse_proxy localhost:5173
    }
}
```

nginx:

```nginx
server {
    listen 80;
    server_name dashboard.dev;

    # Exact /api and /api/* to Litestar, path and query unchanged.
    # The /api/ prefix does not match /apiary, which stays with the SPA.
    location = /api {
        proxy_pass http://127.0.0.1:8000;
        proxy_buffering off;  # NDJSON responses stream line by line
    }
    location ^~ /api/ {
        proxy_pass http://127.0.0.1:8000;
        proxy_buffering off;
    }

    # Everything else to Vite, WebSocket upgrades included.
    location / {
        proxy_pass http://localhost:5173;
        proxy_http_version 1.1;
        proxy_set_header Upgrade $http_upgrade;
        proxy_set_header Connection "upgrade";
    }
}
```

Then start the launcher with the domain allowed:

```bash
PARA_DEV_ALLOWED_HOSTS=dashboard.dev ./dev.sh
```

## Backend: install and start

Normally `./dev.sh` starts the backend; these steps are for running or
debugging the service on its own. From `backend/`:

```bash
uv sync                          # install dependencies from uv.lock
uv run uvicorn para_dashboard.app:create_app --factory \
    --host 127.0.0.1 --port 8000
```

The app listens on `127.0.0.1:8000`. If the port is occupied, uvicorn exits
with an error instead of silently picking another one.

Run the tests (they exercise the HTTP boundary only, no server needed):

```bash
uv run pytest
```

## Frontend: install and start

Normally `./dev.sh` starts the frontend; these steps are for running or
debugging the service on its own. From `frontend/`:

```bash
npm ci                           # install dependencies from package-lock.json
npm run dev
```

Vite listens on port **5173** with `strictPort`, so it fails clearly when the
port is occupied instead of choosing another one.

Type-check without a server:

```bash
npm run type-check
```

Run the unit tests (Vitest):

```bash
npm run test
```

Build for production (also runs the type-check):

```bash
npm run build
```

### Dev wiring

The dev server proxies the exact path `/api` and any `/api/*` prefix to
`http://127.0.0.1:8000` without rewriting the path or query, so pages can use
relative, same-origin API calls. Other paths (for example `/apiary`) are not
proxied and are served by the SPA. In
[fallback mode](#fallback-mode-one-development-domain) an external reverse
proxy reproduces the same routing, and the Host header of the development
domain is allowed through `PARA_DEV_ALLOWED_HOSTS`.

## Smoke verifications

With both servers running, the bootstrap can be verified three ways:

1. **Independent backend read** — no frontend involved:

   ```bash
   curl -i http://127.0.0.1:8000/api/v1/entities
   ```

   Expect `200`, `content-type: application/x-ndjson`,
   `cache-control: no-store`, and a body of two lines:

   ```text
   {"type":"start","providers":[]}
   {"type":"end","status":"success"}
   ```

2. **Relative same-origin read from the minimal page** — open
   `http://localhost:5173/` in a browser. The page fetches
   `/api/v1/entities` relatively on mount, parses the stream, and shows
   "Smoke read succeeded" with `status "success"` and `0 Provider(s)
   selected`. The button re-runs the read. The same request can be checked
   with curl through the proxy:

   ```bash
   curl -i http://localhost:5173/api/v1/entities
   ```

   Expect the same NDJSON body, proving the proxy forwards `/api/*` unchanged.

3. **Launcher contract** — the supervision behavior around `./dev.sh`:

   - With something already listening on 8000 (for example a manual
     `uv run uvicorn ...`), `./dev.sh` fails immediately naming the
     occupied port and starts nothing; the existing listener is untouched.
   - Exact API paths reach the backend unchanged, and unknown API paths get
     the backend's documented problem 404 (`route_not_found`) rather than
     the SPA:

     ```bash
     curl -i http://localhost:5173/api/nope   # 404, application/problem+json
     curl -i http://localhost:5173/apiary     # 200, the SPA's HTML
     ```

   - Editing a frontend file while the browser is open updates the page
     without a reload (Vite hot reload over the same-origin WebSocket).
   - Ctrl-C (or OpenChamber's Stop) exits the launcher with status 0 and
     releases both ports:

     ```bash
     ss -ltn | grep -E ':(5173|8000)'   # no output
     ```

## Continuous integration

[`.github/workflows/ci.yml`](.github/workflows/ci.yml) runs on every branch
push and every `v*` tag push, against the commit being pushed, and fails the
run when any check fails. Three jobs run in parallel:

| Job        | Checks                                                                           |
| ---------- | -------------------------------------------------------------------------------- |
| `backend`  | `uv run pytest` in `backend/` — the HTTP-boundary API tests.                     |
| `frontend` | `npm ci`, `npm run type-check`, and `npm run test` (Vitest) in `frontend/`.      |
| `browser`  | `npm run test:e2e` — the Playwright Chromium smoke suite against the live stack. |

The checks need no production credentials: the app runs with no Providers
configured, and the jobs use only the repository's own tooling. The browser
job starts the documented services itself — Litestar on 8000, Vite on 5173 —
and fails the run if either does not become ready in time; Vite's readiness
check goes through the proxy, so the suite only starts once the
browser-to-API route answers end to end. Every `v*` tag push runs the same
checks; release publication (a separate workflow) restricts itself to the
canonical `vMAJOR.MINOR.PATCH` form.

Run the same checks locally:

```bash
cd backend && uv run pytest          # backend tests

cd ../frontend
npm ci                               # once per checkout
npm run type-check                   # vue-tsc
npm run test                         # Vitest unit tests
npx playwright install --with-deps chromium   # once per machine
npm run test:e2e                     # browser smoke suite
```

Outside CI, `npm run test:e2e` reuses an already-running stack (for example
`./dev.sh`); in CI it never reuses a server, so an occupied port fails the
run instead of testing a stranger.
