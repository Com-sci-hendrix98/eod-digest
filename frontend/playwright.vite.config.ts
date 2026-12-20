import { defineConfig } from 'vite'
import react from '@vitejs/plugin-react'

const apiPort = Number(process.env.EOD_E2E_API_PORT)
if (!Number.isInteger(apiPort) || apiPort <= 0) {
  throw new Error('EOD_E2E_API_PORT must contain the verified mock backend port.')
}

export default defineConfig({
  root: process.cwd(),
  plugins: [react()],
  server: {
    host: '127.0.0.1',
    port: 0,
    strictPort: true,
    proxy: {
      '/api': `http://127.0.0.1:${apiPort}`,
      '/auth': `http://127.0.0.1:${apiPort}`,
      '/healthz': `http://127.0.0.1:${apiPort}`,
    },
  },
})
