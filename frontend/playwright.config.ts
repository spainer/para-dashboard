import { defineConfig } from '@playwright/test'

// playwright.config.ts runs in Node, but the project carries no @types/node;
// declare just the piece used here so the file stays dependency-free (same
// pattern as vite.config.ts).
declare const process: { env: Record<string, string | undefined> }

// Both services share one lifecycle: the suite starts them with the
// documented commands (README: "Starting the dashboard" and
// "Backend/Frontend: install and start"), waits up to two minutes for each
// to answer, and pipes their logs into the test output. In CI it never
// reuses a server, so an occupied port fails the run instead of silently
// testing a stranger; outside CI an already-running stack (for example
// ./dev.sh) is reused as-is.
function service(command: string, cwd: string, url: string) {
  return {
    command,
    cwd,
    url,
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
    // Litestar, gated on the contract's zero-Provider stream answering 200.
    service(
      'uv run uvicorn para_dashboard.app:create_app --factory --host 127.0.0.1 --port 8000',
      '../backend',
      'http://127.0.0.1:8000/api/v1/entities',
    ),
    // Vite, gated through the proxy: the suite only starts once the
    // documented browser-to-API route answers end to end.
    service('npm run dev', '.', 'http://localhost:5173/api/v1/entities'),
  ],
})
