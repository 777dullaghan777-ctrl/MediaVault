import { defineConfig } from 'vite';
import react from '@vitejs/plugin-react';

// В dev-режиме проксируем /api на локальный FastAPI-бэкенд.
export default defineConfig({
  plugins: [react()],
  server: {
    port: 5173,
    proxy: {
      '/api': {
        target: 'http://127.0.0.1:8000',
        changeOrigin: true,
      },
    },
  },
});
