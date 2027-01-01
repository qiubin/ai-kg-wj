import { defineConfig } from 'vite'
import react from '@vitejs/plugin-react'

import { readFileSync, existsSync } from 'fs'
import { createHash } from 'crypto'
import { resolve } from 'path'
const source = name => {
  const file = resolve(process.cwd(), '../../integration', name)
  return existsSync(file) ? readFileSync(file, 'utf8') : ''
}
const drl = source('HCM.drl'), helper = source('hcm/Decision.java')
const artifact = [drl, helper].map(s=>createHash('sha256').update(s).digest('hex')).join('')
export default defineConfig({
  define: { __HCM_SOURCE__: JSON.stringify({ drl, helper, artifact }) },
  plugins: [react()],
  server: {
    port: 3001,
    proxy: {
      '/api/knowledge': { target: 'http://127.0.0.1:5183', changeOrigin: true },
      '/api': {
        target: 'http://localhost:8082',
        changeOrigin: true
      },
      '/pipeline-api': {
        target: 'http://localhost:8001',
        changeOrigin: true,
        rewrite: (path) => path.replace(/^\/pipeline-api/, '/api')
      }
    }
  },
  preview: {
    port: 5173,
    proxy: {
      '/api/knowledge': { target: 'http://127.0.0.1:5183', changeOrigin: true },
      '/api': {
        target: 'http://localhost:8082',
        changeOrigin: true
      },
      '/pipeline-api': {
        target: 'http://localhost:8001',
        changeOrigin: true,
        rewrite: (path) => path.replace(/^\/pipeline-api/, '/api')
      }
    }
  }
})
