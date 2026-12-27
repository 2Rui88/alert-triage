import react from '@vitejs/plugin-react';
import { defineConfig } from 'vitest/config';

/**
 * 开发环境把同源 `/api` 请求代理到本地 API 服务，浏览器始终只访问同源 `/api/v1`。
 * 生产环境由 Nginx 做同源反代（见 docs 与 deploy/），前端不使用绝对后端地址。
 */
const DEV_API_PROXY_TARGET = 'http://127.0.0.1:8000';

export default defineConfig({
  plugins: [react()],
  server: {
    port: 5173,
    proxy: {
      '/api': {
        target: DEV_API_PROXY_TARGET,
        changeOrigin: true,
      },
    },
  },
  build: {
    outDir: 'dist',
    emptyOutDir: true,
    target: 'es2022',
    sourcemap: false,
  },
  test: {
    environment: 'jsdom',
    globals: true,
    setupFiles: ['./src/test/setup.ts'],
    include: ['src/**/*.test.{ts,tsx}'],
    restoreMocks: true,
    clearMocks: true,
    testTimeout: 15000,
    hookTimeout: 15000,
  },
});
