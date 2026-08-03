import { defineConfig } from 'vite';
import react from '@vitejs/plugin-react';

export default defineConfig({
  plugins: [react()],
  server: {
    port: 5185,
    proxy: {
      '/api': {
        target: 'http://127.0.0.1:5183',
        changeOrigin: true
      },
      '/health': {
        target: 'http://127.0.0.1:5183',
        changeOrigin: true
      }
    }
  }
});
