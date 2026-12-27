import '@testing-library/jest-dom/vitest';
import { configure } from '@testing-library/dom';
import { cleanup } from '@testing-library/react';
import { afterEach, vi } from 'vitest';
import { setCsrfToken, setUnauthorizedHandler } from '../api/http';

// 全量测试并行执行时环境较慢，放宽 find*/waitFor 的默认 1s 等待，避免偶发抖动。
configure({ asyncUtilTimeout: 5000 });

/**
 * Vitest 全局测试环境（jsdom）：
 * - 每个用例后清理 DOM、真实定时器、全局 stub 与 http 模块级状态（CSRF / 401 处理器）；
 * - 补齐 jsdom 缺少的 scrollTo 与 clipboard（组件中的非关键副作用）。
 */
afterEach(() => {
  cleanup();
  vi.useRealTimers();
  vi.unstubAllGlobals();
  setCsrfToken(null);
  setUnauthorizedHandler(null);
});

Object.defineProperty(window, 'scrollTo', {
  writable: true,
  configurable: true,
  value: vi.fn(),
});

if (!navigator.clipboard) {
  Object.defineProperty(navigator, 'clipboard', {
    configurable: true,
    value: { writeText: vi.fn(async () => undefined) },
  });
}
