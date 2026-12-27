import { useEffect } from 'react';

const BASE_TITLE = '观澜 · 告警排障工作台';

/** 设置页面标题（SPA 路由切换时同步浏览器标签与辅助技术提示）。 */
export function useDocumentTitle(title: string): void {
  useEffect(() => {
    document.title = title.trim() === '' ? BASE_TITLE : `${title} · 观澜`;
    return () => {
      document.title = BASE_TITLE;
    };
  }, [title]);
}
