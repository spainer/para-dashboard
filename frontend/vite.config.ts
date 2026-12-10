import { defineConfig } from 'vite'
import vue from '@vitejs/plugin-vue'
import ui from '@nuxt/ui/vite'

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
