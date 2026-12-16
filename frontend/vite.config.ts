import react from '@vitejs/plugin-react'
import type { Plugin } from 'vite'
import { defineConfig } from 'vitest/config'

// Keep the browser-visible dev origin on `localhost`. Cookies are scoped by
// host, not port, so `localhost:5173` shares the session cookie with the OAuth
// callback at `http://localhost:8000`; `127.0.0.1` would be a different host
// and lose the session. Requests to 127.0.0.1:5173 are redirected to localhost.
function canonicalLocalhostPlugin(): Plugin {
  return {
    name: 'code-factory-canonical-localhost',
    configureServer(server) {
      server.middlewares.use((req, res, next) => {
        const host = req.headers.host ?? ''
        if (/^(127\.0\.0\.1|\[::1\])(?::|$)/.test(host)) {
          const canonical = host.replace(/^(127\.0\.0\.1|\[::1\])/, 'localhost')
          res.statusCode = 302
          res.setHeader('Location', `http://${canonical}${req.url ?? '/'}`)
          res.end()
          return
        }
        next()
      })
    },
  }
}

// https://vite.dev/config/
export default defineConfig({
  plugins: [react(), canonicalLocalhostPlugin()],
  server: {
    port: 5173,
    proxy: {
      '/api': {
        target: 'http://127.0.0.1:8000',
        changeOrigin: true,
      },
    },
  },
  test: {
    environment: 'jsdom',
    setupFiles: './src/test/setup.ts',
  },
})
