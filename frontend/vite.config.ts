import { defineConfig } from 'vite'
import vue from '@vitejs/plugin-vue'
import ui from '@nuxt/ui/vite'

// vite.config.ts runs in Node, but the project carries no @types/node;
// declare just the piece used here so the type-check stays dependency-free.
declare const process: { env: Record<string, string | undefined> }

// Fallback mode (README: "Fallback mode: one development domain"): an
// external reverse proxy may serve the app on a development domain, and
// Vite rejects requests whose Host header it does not allow. Read the exact
// hosts from PARA_DEV_ALLOWED_HOSTS (comma-separated) so a domain can be
// configured without editing this file. Unset — the OpenChamber preview
// default — keeps Vite's own localhost-only behaviour. Never allow all
// hosts (`allowedHosts: true`).
const allowedHosts = process.env.PARA_DEV_ALLOWED_HOSTS
  ?.split(',')
  .map((host) => host.trim())
  .filter(Boolean)

export default defineConfig({
  plugins: [
    vue(),
    // The bootstrap page has no routes yet; Nuxt UI links stay plain anchors
    // until vue-router arrives with entity navigation.
    ui({ router: false }),
  ],
  server: {
    port: 5173,
    // Fail instead of selecting another port when 5173 is occupied.
    strictPort: true,
    allowedHosts,
    proxy: {
      // Forward /api and /api/* to Litestar on 8000 without rewriting the
      // path or query, so pages use relative same-origin API calls. Vite
      // matches the key against the full request URL including the query
      // string, so the regex also covers /api?query. Prefixes like /apiary
      // are not API routes and stay with the SPA.
      '^/api(/|\\?|$)': {
        target: 'http://127.0.0.1:8000',
      },
    },
  },
})
