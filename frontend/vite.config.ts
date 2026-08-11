import { defineConfig } from 'vite';
import react from '@vitejs/plugin-react';

export default defineConfig({
  plugins: [react()],
  server: {
    port: 5185,
    proxy: {
      '/api': {
        target: 'http://127.0.0.1:5183',
        changeOrigin: true,
        ws: true // WebSocket（/ws/notifications）也需要代理转发
      },
      '/health': {
        target: 'http://127.0.0.1:5183',
        changeOrigin: true,
        ws: true
      }
    }
  }
});
