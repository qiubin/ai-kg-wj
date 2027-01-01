import { defineConfig } from 'vite';
import react from '@vitejs/plugin-react';

export default defineConfig({
  plugins: [react()],
  build: {
    rolldownOptions: {
      input: { main: 'index.html', clinical: 'hcm-demo.html' },
      output: {
        codeSplitting: {
          groups: [
            {
              name: 'vendor-cytoscape',
              test: /node_modules[\\/]cytoscape/,
              priority: 30,
            },
            {
              name: 'vendor-echarts',
              test: /node_modules[\\/](echarts|zrender)/,
              priority: 25,
            },
            {
              name: 'vendor-antd',
              test: /node_modules[\\/](antd|@ant-design|rc-|@rc-component)/,
              priority: 20,
            },
            {
              name: 'vendor-react',
              test: /node_modules[\\/](react|react-dom|react-router|scheduler)/,
              priority: 15,
            },
          ],
        },
      },
    },
  },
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
