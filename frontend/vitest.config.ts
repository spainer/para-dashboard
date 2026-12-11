import { defineConfig } from 'vitest/config'
import vue from '@vitejs/plugin-vue'
import ui from '@nuxt/ui/vite'

// Dedicated Vitest config. The Nuxt UI Vite plugin is mirrored from
// vite.config.ts because the runtime components import from its generated
// "#imports" module; without it the components cannot load in tests. The
// tests cover src/ only — the browser smoke suite in e2e/ belongs to
// Playwright (npm run test:e2e).
export default defineConfig({
  plugins: [vue(), ui({ router: false })],
  test: {
    environment: 'jsdom',
    include: ['src/**/*.spec.ts'],
  },
})
