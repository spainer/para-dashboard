# PARA Dashboard

A personal dashboard for the PARA method (Projects, Areas, Resources, Archives).
The backend is a [Litestar](https://litestar.dev) app serving a versioned REST
API; the frontend is a [Vue 3](https://vuejs.org) app built with
[Vite](https://vite.dev) and [Nuxt UI](https://ui.nuxt.com). See
[`GLOSSARY.md`](GLOSSARY.md) for the domain vocabulary and
[`docs/openapi.yaml`](docs/openapi.yaml) for the v1 REST contract.

The dashboard implements the Provider runtime, entity browsing, and entity
contents: `GET /api/v1/entities` streams one result per configured Provider
and the page renders the merged result as a collapsible PARA category tree;
selecting an entity streams its contents — files as download links, notes as
metadata whose titles open a read-only overlay that fetches the note body on
demand, task lists as trees — and file downloads stream exact bytes as
attachments. Providers are deployment configuration (`PARA_PROVIDERS`, read
at startup); with it unset the dashboard legitimately streams a start line
with no Providers and an end line with `success`. The bundled File provider
plugin (issue #24) serves regular files from a PARA folder tree; the bundled
Markdown provider plugin (issue #25) serves folder-backed Markdown notes the
same way; the test Task provider plugin (issue #26) serves a
deterministic non-PARA task export explicitly mapped onto `Projects/travel`.
Undocumented `/api/v1` paths return the documented `route_not_found` problem
404.

## Repository layout

| Path         | Contents                                               |
| ------------ | ------------------------------------------------------ |
| `dev.sh`     | One-command dev launcher: both services, one action    |
| `backend/`   | Litestar app, uv-managed, package `para_dashboard`     |
| `frontend/`  | Vue 3 + Nuxt UI + Vite app                             |
| `providers/` | Independently packaged Provider plugins (sample, file, markdown, task) |
| `Dockerfile` | One private ARM64 container: SPA + API + bundled plugins on one port |
| `scripts/`   | `verify-container.sh` (native build verification), `smoke-image.sh` + `publish-release.sh` (release publication) |
| `docs/`      | REST contract (`openapi.yaml`), agent and domain docs  |
| `.github/`   | CI push checks and the release workflow                |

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

### Provider configuration

Providers are deployment configuration, read once at startup — restart the
backend to apply changes. Two environment variables control it:

| Variable                        | Meaning                                                                     |
| ------------------------------- | --------------------------------------------------------------------------- |
| `PARA_PROVIDERS`                | JSON list of Provider records. Unset: the dashboard runs with no Providers. |
| `PARA_PROVIDER_TIMEOUT_SECONDS` | Per-Provider enumeration timeout in seconds; default `15`.                  |

Each record configures one Provider instance:

```json
[
  {
    "id": "alpha",
    "displayName": "Alpha",
    "plugin": "sample",
    "settings": { "variant": "alpha" },
    "credentials": { "token": "..." }
  }
]
```

- `id` and `displayName` are required. The `id` is what the `providerId`
  query filter and the item routes refer to.
- `plugin` names the entry point in the `para_dashboard.providers`
  entry-point group. The dashboard discovers the plugin through the entry
  point and never imports it.
- `settings` and `credentials` go to the plugin's factory at activation. The
  dashboard never logs or serves them — not even when activation fails.
- Malformed configuration fails startup: invalid JSON, a missing, blank, or
  duplicated `id`, or an unknown field all raise and the app never serves
  traffic.
- A Provider whose plugin cannot load or activate is isolated: its stream
  result reports `provider_unavailable` while every other Provider stays
  active. A read that exceeds the timeout reports `provider_timeout` — a
  failure, never a silent absence.

### Sample Provider plugin

`providers/sample` is an independently packaged plugin — its own
distribution, registered in the `para_dashboard.providers` entry-point group —
so it exercises the plugin contract a real Source App plugin uses. It is a
backend dev dependency (`uv sync` in `backend/` installs it), registered
under the entry-point name `sample`, and serves deterministic data selected
by its `variant` setting: `alpha` and `beta` are clean datasets whose
normalized entity names overlap (`"Travel"`/`"travel"`,
`"Gym Membership"`/`"gym  membership"`) so the browse UI has something to
merge; `empty`, `collide`, `collide-mate`, `issue`, `slow`, `broken`,
`blank-name`, and `bad-category` reproduce the timeout, collision, issue, and
contract-violation behaviors in development and tests. It ships no Source App
connection; item reads serve the same deterministic data over the contents,
note-body, and file-download routes.

`./dev.sh` and the Playwright suite default to two sample records (alpha and
beta); a deployment overrides `PARA_PROVIDERS` with its own.

### File provider plugin

`providers/file` is the bundled File provider plugin (issue #24): the same
independently packaged plugin shape as the sample, registered under the
entry-point name `file`. The dashboard knows no plugins: it discovers this
one through the entry point like any other. A deployment opts into
folder-backed file downloads by installing the plugin distribution alongside
the dashboard; the dev stack and the test suite install it with `uv sync` in
`backend/`. It serves the regular files of a PARA folder tree: the entities
are the immediate child directories of the four exact PARA category folders
(`Projects`, `Areas`, `Resources`, `Archives`) under its root — including
explicitly empty ones — and every regular file below an entity is listed at
its entity-relative path, recursively, regardless of extension. Symlinks
below the root are ignored everywhere, including links that point inside the
root; a download streams the file's exact bytes as an attachment, and the
open re-enforces containment and the no-symlink rule, so an entry
substituted after listing fails the download instead of escaping the tree.

The plugin needs no credentials; `root` is its only setting — an absolute
path to a real directory:

```json
[
  {
    "id": "files",
    "displayName": "Files",
    "plugin": "file",
    "settings": { "root": "/srv/para" }
  }
]
```

The documented deployment mounts the PARA tree read-only into the backend —
a bind mount with the `ro` flag keeps every plugin code path from writing to
the source. A deployment that keeps several trees registers one record per
mount:

```json
[
  {
    "id": "work",
    "displayName": "Work Files",
    "plugin": "file",
    "settings": { "root": "/mnt/work/para" }
  },
  {
    "id": "personal",
    "displayName": "Personal Files",
    "plugin": "file",
    "settings": { "root": "/mnt/personal/para" }
  }
]
```

Layout and failure rules:

- Only immediate child directories of a category folder are entities; files
  directly under the root or a category folder are not.
- A missing root, a root that is not a real directory, or a category path
  that exists but is not a directory fails the whole read; a missing category
  folder simply contributes no entities. An unreadable category folder fails
  the whole read too: the contract's issues are entity-scoped, so an
  enumeration failure has no narrower scope to report at.
- Within an entity, a nested directory that cannot be read keeps its readable
  siblings alive behind one files-section error; opening an unreadable file
  fails the read, and a file removed after listing confirms absence (404)
  rather than failing.
- The plugin declares the `files` capability only: Markdown notes are served
  by the Markdown provider plugin below, and hierarchical tasks by the Task
  provider plugin below.

### Markdown provider plugin

`providers/markdown` is the bundled Markdown provider plugin (issue #25):
the same independently packaged plugin shape as the sample, registered under
the entry-point name `markdown`. The dashboard knows no plugins: it discovers
this one through the entry point like any other. A deployment opts into
folder-backed Markdown notes by installing the plugin distribution alongside
the dashboard; the dev stack and the test suite install it with `uv sync` in
`backend/`. It serves the Obsidian Markdown notes of a PARA folder tree on
the same layout as the File provider: the entities are the immediate child
directories of the four exact PARA category folders (`Projects`, `Areas`,
`Resources`, `Archives`) under its root — including explicitly empty ones —
and every regular file below an entity whose name ends in `.md`, in any
case, is listed as a note at its entity-relative path, recursively. No
vault markers or frontmatter are required, and empty notes are valid.
Symlinks below the root are ignored everywhere, including links that point
inside the root; a read re-enforces containment and the no-symlink rule
component-wise, so an entry substituted after listing fails the read instead
of escaping the tree.

The plugin needs no credentials; `root` is its only setting — an absolute
path to a real directory:

```json
[
  {
    "id": "notes",
    "displayName": "Notes",
    "plugin": "markdown",
    "settings": { "root": "/srv/para" }
  }
]
```

The documented deployment mounts the PARA tree read-only into the backend —
a bind mount with the `ro` flag, as the File provider section documents. The
same mount can serve both folder plugins, one record each, pointed at the
same path:

```json
[
  {
    "id": "files",
    "displayName": "Files",
    "plugin": "file",
    "settings": { "root": "/srv/para" }
  },
  {
    "id": "notes",
    "displayName": "Notes",
    "plugin": "markdown",
    "settings": { "root": "/srv/para" }
  }
]
```

The two plugins are opt-in independently — with no record, a plugin scans
nothing — and with a shared root the same Markdown file can appear in both
Files and Notes; the two Providers operate independently.

A note body is the file's unrendered UTF-8 source, served exactly: no
re-encoding, no substitution. The frontend renders it read-only — headings,
lists with disabled task checkboxes, fenced and indented code, blockquotes,
and links limited to safe destinations — and unresolved Obsidian syntax
(`[[wikilinks]]`, tags, callout markers) stays legible literal text.

Layout and failure rules:

- Only immediate child directories of a category folder are entities; files
  directly under the root or a category folder are not.
- A missing root, a root that is not a real directory, or a category path
  that exists but is not a directory fails the whole read; a missing category
  folder simply contributes no entities. An unreadable category folder fails
  the whole read too: the contract's issues are entity-scoped, so an
  enumeration failure has no narrower scope to report at.
- Within an entity, a nested directory that cannot be read keeps its
  readable notes alive behind one notes-section error; opening an
  unreadable note — including one whose bytes are not valid UTF-8 — fails
  the read, and a note removed after listing confirms absence (404) rather
  than failing.
- The plugin declares the `notes` capability only: regular files belong to
  the File provider, and hierarchical tasks to the Task provider plugin
  below.

### Task provider plugin

`providers/task` is the test Task provider plugin (issue #26): the same
independently packaged plugin shape as the sample, registered under the
entry-point name `task`. The dashboard knows no plugins: it discovers this
one through the entry point like any other. It simulates a non-PARA Source
App — "Trip Planner" — whose deterministic task export is explicitly mapped
onto the PARA destination `Projects/travel` (the issue #8 resolution): the
enumeration reports exactly the entities the export maps to, and a contents
read of one serves its named task lists. There is no Source App connection
and no production credentials.

The export is a deterministic tree of tasks; each source item either
carries an explicit PARA mapping — an entity and a task-list name — or
none. Mapped items are served as named task lists in order of first
appearance, each keeping the source order of its items and subtasks, with
independent per-task statuses (a completed child under an open parent, and
the reverse), calendar due dates — including a fixed past due date on an
open task, so it is deterministically overdue at any run time — and the
optional Source App link and timestamps exactly where the Provider reports
them. Unmapped items are omitted everywhere, their subtasks included, even
a subtask that carries its own mapping. Task paths are synthetic
(`Tasks/<list-slug>/<task-slug>.md`, nested under the parent's slug),
matched exactly and case-sensitively, and unique across lists and nesting.

The plugin takes no configuration. A record carrying `settings` or
`credentials` fails activation — isolated to the affected Provider — instead
of silently discarding them:

```json
[
  {
    "id": "tasks",
    "displayName": "Tasks",
    "plugin": "task"
  }
]
```

The plugin is installed by the dev stack and the test suite (`uv sync` in
`backend/`) but is not activated there: `./dev.sh` and the Playwright suite
configure the sample records. The backend tests reach it through the `task`
entry point exactly as a deployment loads it. The integrated journey — the
File, Markdown, and Task plugins over one real shared root, merged
providers, and targeted retry — is the standalone HTTP acceptance suite
`tests/test_acceptance_journey.py` (issue #28), which runs in the backend
push check without production credentials.

Capability and failure rules:

- The plugin declares the `tasks` capability only: files and notes are
  unsupported kinds, and a direct read of either reports absence.
- An entity the export does not map to is confirmed absent; the contents
  read resolves keys on its own, without a prior listing.
- The frontend renders the task lists as trees and flags an open task past
  its calendar due date as overdue; the Source App link appears only when
  the Provider reported one.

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

With both servers running (`./dev.sh` defaults to the two sample Providers),
the dashboard can be verified three ways:

1. **Independent backend read** — no frontend involved:

   ```bash
   curl -i http://127.0.0.1:8000/api/v1/entities
   ```

   Expect `200`, `content-type: application/x-ndjson`,
   `cache-control: no-store`, and a stream of: a start line listing the two
   configured sample Providers (configuration order), one result line per
   Provider in completion order, and an end line:

   ```text
   {"type":"start","providers":[{"id":"alpha","displayName":"Alpha","sourceAppName":"PARA Sample"},{"id":"beta","displayName":"Beta","sourceAppName":"PARA Sample"}]}
   {"type":"provider","providerId":"alpha","status":"success","entities":[...],"errors":[]}
   {"type":"provider","providerId":"beta","status":"success","entities":[...],"errors":[]}
   {"type":"end","status":"success"}
   ```

   With `PARA_PROVIDERS` unset the stream is the documented zero-Provider
   pair: `{"type":"start","providers":[]}` then
   `{"type":"end","status":"success"}`.

   The same independent read covers one entity's contents (issue #23):
   selecting an entity reads all configured Providers fresh, without
   fetching bodies — files arrive as download links:

   ```bash
   curl -i http://127.0.0.1:8000/api/v1/projects/travel
   ```

   Expect `200`, `content-type: application/x-ndjson`, and the same stream
   shape: a start line with the same two Providers, one result line per
   Provider carrying `files`, `notes`, `taskLists`, and `errors` for the
   entity, and an end line:

   ```text
   {"type":"start","providers":[...]}
   {"type":"provider","providerId":"alpha","status":"success","files":[{"title":"Travel Checklist","relativePath":"Files/Checklist.pdf","sizeBytes":687,"mimeType":"application/pdf","downloadUrl":"/api/v1/projects/travel/files/alpha/Files/Checklist.pdf"}],"notes":[...],"taskLists":[...],"errors":[]}
   {"type":"provider","providerId":"beta","status":"success","files":[...],"notes":[...],"taskLists":[...],"errors":[]}
   {"type":"end","status":"success"}
   ```

   Each result line carries its own `status` (`success`, `failed`, or
   `absent`): a Provider that did not list the entity still reads it and
   reports its absence with empty collections, and the end line summarizes
   the whole read (`success`, `partial`, `failed`, or `absent`).

   A download link then serves the file as an attachment:

   ```bash
   curl -i http://127.0.0.1:8000/api/v1/projects/travel/files/alpha/Files/Checklist.pdf
   ```

   Expect `200`, `content-type: application/pdf`,
   `content-disposition: attachment; filename="sample-checklist.pdf"` (the
   download's filename is independent of the item's relative path),
   `content-length: 687`, and a minimal but genuinely openable single-page
   PDF as the body (the sample's deterministic data — not placeholder text).

   A note's title opens the read-only overlay, which reads the body over
   the note route (issue #25):

   ```bash
   curl -i http://127.0.0.1:8000/api/v1/projects/travel/notes/alpha/Notes/Index.md
   ```

   Expect `200`, `content-type: application/json`, and the `NoteBody`
   document carrying the note's exact source — the sample's deterministic
   body (newlines JSON-escaped):

   ```json
   {"markdown": "# Travel\n\nDeterministic sample body for Notes/Index.md.\n"}
   ```

2. **Relative same-origin read from the browse page** — open
   `http://localhost:5173/` in a browser. The page fetches
   `/api/v1/entities` relatively on mount, parses the stream, merges it by
   `(category, entityRef)`, and renders the collapsible PARA category tree:
   Projects, Areas, Resources, Archives. `"Travel"` and `"travel"` appear as
   one row with two contributor dots (Alpha and Beta), spelled by the lowest
   Provider ID; the Provider legend above the tree explains the dots. The
   same request can be checked with curl through the proxy:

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

## Run as one private container

The `Dockerfile` at the repository root builds one linux/arm64 image for the
dashboard (issue #29, parent spec #17): the built frontend, the Litestar
backend, and the bundled File and Markdown provider plugins — one image, one
port. The app serves the built SPA and the versioned API together
(`PARA_WEB_DIST` is baked into the image), so app and API are same-origin by
construction; the Task provider is test-only and stays out of the image.

```bash
docker build --platform linux/arm64 -t para-dashboard:local .
```

### Private network access

The container listens on port 8000 and carries no credentials of its own.
Run it behind the owner's private same-origin reverse proxy on a trusted
network (for example WireGuard), and never expose the app port directly or
to the public internet: publish it on the Docker host's loopback so the
proxy is the only way in, and let the proxy own TLS.

Because one port serves both the SPA and the API, the proxy forwards
everything to the container — unlike the development fallback mode there is
no `/api` split. (The app itself still keeps the exact `/api` and `/api/*`
prefixes for the API and everything else for the SPA, so unknown API paths
keep returning the documented problem 404.)

Caddy (`Caddyfile`):

```caddyfile
dashboard.example {
    reverse_proxy 127.0.0.1:8123
}
```

nginx:

```nginx
server {
    listen 80;
    server_name dashboard.example;

    # One upstream: the container serves the SPA and the API on one port.
    location / {
        proxy_pass http://127.0.0.1:8123;
        proxy_buffering off;  # NDJSON responses stream line by line
    }
}
```

### Runtime secrets

Provider configuration is deployment configuration, read once at startup —
the same two variables as [Provider configuration](#provider-configuration):
`PARA_PROVIDERS` (the JSON record list; unset runs with no Providers) and
`PARA_PROVIDER_TIMEOUT_SECONDS`. Malformed configuration fails startup, so a
broken deployment never serves traffic. The bundled File and Markdown
plugins need no credentials; a plugin that does takes them in its record's
`credentials`, and the dashboard never logs or serves them.

Keep the configuration in an env file on the host — never baked into the
image, never committed — and pass it at runtime:

```bash
docker run -d --name para-dashboard \
    -p 127.0.0.1:8123:8000 \
    --env-file para.env \
    -v /srv/para:/srv/para:ro \
    para-dashboard:local
```

with `para.env` (mode `600`, on the host only):

```text
PARA_PROVIDERS=[{"id":"files","displayName":"Files","plugin":"file","settings":{"root":"/srv/para"}}]
```

### Read-only PARA mounts

Mount the PARA tree read-only — the `:ro` flag keeps every plugin code path
from writing to the source, and the container's non-root user (UID `10001`)
has no write path either. The File provider's `root` setting points at the
mount point, as above. The host directory must be readable by UID `10001`
(or world-readable) for the container to serve it.

### Verify the container build natively

`scripts/verify-container.sh` replicates the Dockerfile's build steps on the
host — the native linux/arm64 candidate, no container runtime required — and
verifies the issue #29 acceptance criteria: the app with no active Providers
(the startup default) serving SPA and API on one port with the documented
API 404s, then a File fixture read from a write-protected tree — byte-exact
downloads, the tree untouched. A real `:ro` bind mount needs privileges
unavailable in unprivileged environments, so the script write-protects the
fixture instead; the container enforces the same property with the mount's
`ro` flag.

```bash
./scripts/verify-container.sh          # full native verification (build + checks)
./scripts/verify-container.sh --url http://127.0.0.1:8123   # smoke a running one
```

The full run builds the frontend and a throwaway Python environment (it
never touches the development `backend/.venv`), starts the app twice — once
with no Providers, once with the File plugin over the fixture — and reports
every check; any failure exits nonzero. The `--url` run executes the same
zero-Provider HTTP checks against an already-running dashboard: they are the
first phase of `scripts/smoke-image.sh`, the native smoke test the release
workflow runs against the built image before publishing it (see
[Releases](#releases)).

## Releases

Pushing a canonical stable tag publishes one tested image to the GHCR
package `ghcr.io/spainer/para-dashboard` (issue #30, resolving the #12
release contract):

```bash
git tag v1.0.0
git push origin v1.0.0
```

[`.github/workflows/release.yml`](.github/workflows/release.yml) validates
the tag, runs the full CI check suite (the same three jobs as CI) on the
tagged commit, then — on a native linux/arm64 runner — builds the
linux/arm64 image with the source revision recorded as an OCI label,
smoke-tests the exact candidate natively (`scripts/smoke-image.sh`: the
zero-Provider startup checks against the running image, then a restart with
runtime configuration and a read-only fixture mount), and pushes that same
tested image under the tag — never rebuilt for publication. The publication
rules:

- **Canonical tags only.** The tag must be `vMAJOR.MINOR.PATCH` — each
  component a nonnegative integer, no leading zeros except zero itself.
  Prereleases, build metadata, and any other tag shape skip publication
  (their runs stay green). A canonical tag too long to be used verbatim as
  a Docker tag (over 128 characters) fails validation — a release never
  renames a tag.
- **Version tags are immutable.** A rerun of a published tag reuses the
  published image only when the image's recorded source revision matches
  the tagged commit; a mismatch fails the run rather than replacing the
  image. A matching rerun still reconciles `latest`, so a failed run can be
  repaired without rebuilding.
- **`latest` points at the numerically highest published stable version** —
  highest per component, not lexicographically — on every run, including
  repairs and backports, and it never moves backwards. A tag counts for
  this only when its image records the workflow's source revision, so an
  out-of-band push can never take the alias.
- **Publication is serialized** across runs (one at a time, queueed rather
  than cancelled), so two tag pushes never race for the alias.

Pull a published release:

```bash
docker pull ghcr.io/spainer/para-dashboard:v1.0.0   # or :latest
```

The GHCR package must be set to **public** once — GitHub creates packages
private by default. The workflow verifies on every run that the image pulls
anonymously — the registry itself is the authority for what "public" means
— and fails loudly while it is private, pointing at the one-time settings
page (the workflow authenticates with the run's `GITHUB_TOKEN` and needs no
stored secrets). The image carries the same runtime contract as
[Run as one private container](#run-as-one-private-container): port 8000,
`PARA_PROVIDERS` at runtime, PARA trees mounted read-only.

## Continuous integration

[`.github/workflows/ci.yml`](.github/workflows/ci.yml) runs on every branch
push and every `v*` tag push, against the commit being pushed, and fails the
run when any check fails. Three jobs run in parallel:

| Job        | Checks                                                                            |
| ---------- | --------------------------------------------------------------------------------- |
| `backend`  | `uv run pytest` in `backend/` — the HTTP-boundary API tests, including the integrated acceptance journey (issue #28): the real File, Markdown, and Task plugins over one shared root. |
| `frontend` | `npm ci`, `npm run type-check`, and `npm run test` (Vitest) in `frontend/`.       |
| `browser`  | `npm run test:e2e` — the Playwright Chromium browse suite against the live stack. |

The checks need no production credentials: the backend tests are hermetic
about Provider configuration, and the browser job runs the repository's own
sample Provider plugin with deterministic local data. The browser job starts
the documented services itself — Litestar on 8000 with the sample Providers
configured, Vite on 5173 — and fails the run if either does not become ready
in time; Vite's readiness check goes through the proxy, so the suite only
starts once the browser-to-API route answers end to end. Every `v*` tag push
runs the same checks; the release workflow (see [Releases](#releases))
restricts itself to the canonical `vMAJOR.MINOR.PATCH` form and gates
publication on this same suite passing on the tagged commit.

Run the same checks locally:

```bash
cd backend && uv run pytest          # backend tests

cd ../frontend
npm ci                               # once per checkout
npm run type-check                   # vue-tsc
npm run test                         # Vitest unit tests
npx playwright install --with-deps chromium   # once per machine
npm run test:e2e                     # browser browse suite
```

Outside CI, `npm run test:e2e` reuses an already-running stack (for example
`./dev.sh`); in CI it never reuses a server, so an occupied port fails the
run instead of testing a stranger.
