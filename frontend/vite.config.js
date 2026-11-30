import { defineConfig, loadEnv } from 'vite'
import react from '@vitejs/plugin-react'

export default defineConfig(({ mode }) => {
  const rootEnv = loadEnv(mode, '..', '')
  const currentEnv = loadEnv(mode, '.', '')
  const apiKey = currentEnv.VITE_DEDUP_API_KEY || rootEnv.DEDUP_API_KEY || ''
  const proxyHeaders = apiKey ? { 'x-api-key': apiKey } : {}

  return {
    plugins: [react()],
    server: {
      port: 5173,
      proxy: {
        '/api': {
          target: 'http://localhost:8000',
          changeOrigin: true,
          headers: proxyHeaders,
        },
        '/health': {
          target: 'http://localhost:8000',
          changeOrigin: true,
          headers: proxyHeaders,
        },
      },
    },
  }
})
