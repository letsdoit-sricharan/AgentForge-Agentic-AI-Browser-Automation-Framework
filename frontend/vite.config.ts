/// <reference types="vitest" />
import { defineConfig } from 'vite';
import react from '@vitejs/plugin-react';
import path from 'path';

// https://vitejs.dev/config/
export default defineConfig({
  plugins: [react()],
  resolve: {
    alias: {
      '@': path.resolve(__dirname, './src'),
    },
  },
  server: {
    port: 3000,
    open: true,
    // The API is same-origin for the app: /api goes to the backend.
    proxy: {
      '/api': { target: process.env.AGENTFORGE_API ?? 'http://localhost:8000', changeOrigin: true },
    },
  },
  // backend/scripts/run_on_wifi.ps1 (vite preview): the built app for phones on
  // the same Wi-Fi. Only this port is reachable from them; /api is forwarded
  // to the backend, which listens on this PC alone (127.0.0.1).
  preview: {
    port: 3000,
    strictPort: true,
    host: true,
    open: false,
    proxy: {
      '/api': { target: process.env.AGENTFORGE_API ?? 'http://127.0.0.1:8000', changeOrigin: true },
    },
  },
  test: {
    environment: 'jsdom',
    globals: true,
    setupFiles: ['./src/test/setup.ts'],
    include: ['src/**/*.test.{ts,tsx}'],
    css: false,
    // The chat page tests take 1.5-3.5 s alone and up to 6 s when every test
    // file runs in parallel: the 5 s default failed them now and then.
    testTimeout: 15_000,
  },
});
