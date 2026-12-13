import { defineConfig } from '@playwright/test'

// playwright.config.ts runs in Node, but the project carries no @types/node;
// declare just the piece used here so the file stays dependency-free (same
// pattern as vite.config.ts).
declare const process: { env: Record<string, string | undefined> }

// The e2e stack runs against the sample Provider plugin (providers/sample,
// a backend dev dependency): two independent records whose normalized entity
// names overlap ("Travel"/"travel", "Gym Membership"/"gym  membership"), so
// the browse journey verifies a merged category tree. A deployment
// configures its own Providers through PARA_PROVIDERS (README: "Provider
// configuration"); this is the development default, matching dev.sh.
const SAMPLE_PROVIDERS = JSON.stringify([
  {
    id: 'alpha',
    displayName: 'Alpha',
    plugin: 'sample',
    settings: { variant: 'alpha' },
  },
  {
    id: 'beta',
    displayName: 'Beta',
    plugin: 'sample',
    settings: { variant: 'beta' },
  },
])

// Both services share one lifecycle: the suite starts them with the
// documented commands (README: "Starting the dashboard" and
// "Backend/Frontend: install and start"), waits up to two minutes for each
// to answer, and pipes their logs into the test output. In CI it never
// reuses a server, so an occupied port fails the run instead of silently
// testing a stranger; outside CI an already-running stack (for example
// ./dev.sh) is reused as-is.
function service(
  command: string,
  cwd: string,
  url: string,
  env: Record<string, string> = {},
) {
  return {
    command,
    cwd,
    url,
    // Playwright's webServer env takes string values only; drop the
    // undefined holes process.env can carry.
    env: Object.fromEntries(
      Object.entries({ ...process.env, ...env }).filter(
        (entry): entry is [string, string] => entry[1] !== undefined,
      ),
    ),
    reuseExistingServer: !process.env.CI,
    timeout: 120_000,
    stdout: 'pipe' as const,
    stderr: 'pipe' as const,
  }
}

export default defineConfig({
  testDir: './e2e',
  timeout: 60_000,
  retries: 0,
  use: {
    baseURL: 'http://localhost:5173',
  },
  webServer: [
    // Litestar, gated on the entity stream answering 200 with the sample
    // Providers configured.
    service(
      'uv run uvicorn para_dashboard.app:create_app --factory --host 127.0.0.1 --port 8000',
      '../backend',
      'http://127.0.0.1:8000/api/v1/entities',
      { PARA_PROVIDERS: SAMPLE_PROVIDERS },
    ),
    // Vite, gated through the proxy: the suite only starts once the
    // documented browser-to-API route answers end to end.
    //
    // --bypass-lock: Playwright stops the web server with SIGTERM, which
    // `vite dev` does not handle (it releases its process lock on exit and
    // SIGINT only) — without the flag every run would leave a stale lock
    // whose PID lingers as an unreaped zombie that Vite's liveness check
    // still counts as alive, blocking the next start. The safety the lock
    // adds here is already covered by `strictPort` in vite.config.ts: an
    // occupied 5173 fails this run instead of testing a stranger.
    service(
      'npm run dev -- --bypass-lock',
      '.',
      'http://localhost:5173/api/v1/entities',
    ),
  ],
})
