import { defineConfig } from 'vite'
import react from '@vitejs/plugin-react'

// The backend binds to 127.0.0.1:8765 and only accepts an Origin of
// http://localhost:<port> or http://127.0.0.1:<port>, which includes this dev server.
const BACKEND = 'http://127.0.0.1:8765'

export default defineConfig({
  plugins: [react()],
  server: {
    port: 5173,
    proxy: {
      '/api': { target: BACKEND },
      '/ws': { target: BACKEND, ws: true },
    },
  },
})
