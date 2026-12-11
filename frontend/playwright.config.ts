import { defineConfig } from '@playwright/test'

// playwright.config.ts runs in Node, but the project carries no @types/node;
// declare just the piece used here so the file stays dependency-free (same
// pattern as vite.config.ts).
declare const process: { env: Record<string, string | undefined> }

// The smoke suite drives the documented development stack (README:
// "Starting the dashboard" and "Backend/Frontend: install and start"):
// Litestar on 127.0.0.1:8000 and Vite on localhost:5173. Playwright starts
// both services itself and fails the run when one does not become ready in
// time. In CI it never reuses a server, so an occupied port fails the run
// instead of silently testing a stranger; outside CI an already-running
// stack (for example ./dev.sh) is reused as-is.
export default defineConfig({
  testDir: './e2e',
  timeout: 60_000,
  retries: 0,
  use: {
    baseURL: 'http://localhost:5173',
  },
  webServer: [
    {
      command:
        'uv run uvicorn para_dashboard.app:create_app --factory --host 127.0.0.1 --port 8000',
      cwd: '../backend',
      // The contract's zero-Provider stream answers 200 once the API is up.
      url: 'http://127.0.0.1:8000/api/v1/entities',
      reuseExistingServer: !process.env.CI,
      timeout: 120_000,
      stdout: 'pipe',
      stderr: 'pipe',
    },
    {
      command: 'npm run dev',
      cwd: '.',
      url: 'http://localhost:5173',
      reuseExistingServer: !process.env.CI,
      timeout: 120_000,
      stdout: 'pipe',
      stderr: 'pipe',
    },
  ],
})