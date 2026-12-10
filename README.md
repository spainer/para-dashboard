# PARA Dashboard

A personal dashboard for the PARA method (Projects, Areas, Resources, Archives).
The backend is a [Litestar](https://litestar.dev) app serving a versioned REST
API; the frontend is a [Vue 3](https://vuejs.org) app built with
[Vite](https://vite.dev) and [Nuxt UI](https://ui.nuxt.com). See
[`GLOSSARY.md`](GLOSSARY.md) for the domain vocabulary and
[`docs/openapi.yaml`](docs/openapi.yaml) for the v1 REST contract.

The current milestone bootstraps both projects and one smoke-read endpoint. No
Provider runtime is configured yet, so `GET /api/v1/entities` legitimately
streams a start line with no Providers and an end line with `success`.

## Repository layout

| Path        | Contents                                              |
| ----------- | ----------------------------------------------------- |
| `backend/`  | Litestar app, uv-managed, package `para_dashboard`     |
| `frontend/` | Vue 3 + Nuxt UI + Vite app                             |
| `docs/`     | REST contract (`openapi.yaml`), agent and domain docs  |

## Prerequisites

- [uv](https://docs.astral.sh/uv/) — the backend Python version is pinned to
  3.14 in `backend/.python-version`; uv picks it up automatically.
- Node.js `^20.19.0 || >=22.12.0` and npm — the range Vite 8 and Nuxt UI 4
  require.

## Backend: install and start

From `backend/`:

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

From `frontend/`:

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

Build for production (also runs the type-check):

```bash
npm run build
```

### Dev wiring

The dev server proxies the exact path `/api` and any `/api/*` prefix to
`http://127.0.0.1:8000` without rewriting the path or query, so pages can use
relative, same-origin API calls. Other paths (for example `/apiary`) are not
proxied and are served by the SPA.

## Smoke verifications

With both servers running, the bootstrap can be verified two ways:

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
