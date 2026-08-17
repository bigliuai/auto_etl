import { defineConfig } from 'vite';
import react from '@vitejs/plugin-react';

// /api and /ws proxy to the FastAPI backend so the SPA is same-origin in dev.
export default defineConfig({
  plugins: [react()],
  server: {
    port: 3000,
    proxy: {
      '/api': 'http://localhost:8000',
      '/ws': { target: 'ws://localhost:8000', ws: true },
    },
  },
});
