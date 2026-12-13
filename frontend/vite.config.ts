import react from '@vitejs/plugin-react'
import { defineConfig } from 'vite'

// Ports come from the environment so frontend and backend can run anywhere:
//   FRONTEND_PORT  port for the Vite dev server (default 5173)
//   BACKEND_PORT   port where `chief serve` listens (default 8000); /api is proxied there
const frontendPort = Number(process.env.FRONTEND_PORT ?? 5173)
const backendPort = Number(process.env.BACKEND_PORT ?? 8000)
const backendHost = process.env.BACKEND_HOST ?? '127.0.0.1'

export default defineConfig({
  plugins: [react()],
  server: {
    port: frontendPort,
    strictPort: true,
    proxy: { '/api': `http://${backendHost}:${backendPort}` },
  },
  preview: { port: frontendPort, strictPort: true, proxy: { '/api': `http://${backendHost}:${backendPort}` } },
})
