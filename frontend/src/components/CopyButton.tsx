import { useEffect, useRef, useState } from 'react';
import { Icon } from './Icon';

export interface CopyButtonProps {
  text: string;
  label?: string;
  className?: string;
}

/** 复制纯文本到剪贴板；失败时提示手动选择文本，不改变原内容。 */
export function CopyButton({ text, label = '复制', className }: CopyButtonProps) {
  const [state, setState] = useState<'idle' | 'copied' | 'error'>('idle');
  const timerRef = useRef<number | null>(null);

  useEffect(
    () => () => {
      if (timerRef.current !== null) window.clearTimeout(timerRef.current);
    },
    [],
  );

  const scheduleReset = () => {
    if (timerRef.current !== null) window.clearTimeout(timerRef.current);
    timerRef.current = window.setTimeout(() => setState('idle'), 2200);
  };

  const handleCopy = async () => {
    try {
      if (!navigator.clipboard || typeof navigator.clipboard.writeText !== 'function') {
        throw new Error('clipboard unavailable');
      }
      await navigator.clipboard.writeText(text);
      setState('copied');
    } catch {
      setState('error');
    }
    scheduleReset();
  };

  const icon = state === 'copied' ? 'check' : 'copy';
  const visibleLabel = state === 'copied' ? '已复制' : state === 'error' ? '复制失败' : label;

  return (
    <button
      type="button"
      className={['btn', 'btn--ghost', 'btn--sm', 'copy-btn', className].filter(Boolean).join(' ')}
      onClick={() => {
        void handleCopy();
      }}
    >
      <Icon name={icon} size={14} />
      {visibleLabel}
      <span className="sr-only" role="status" aria-live="polite">
        {state === 'copied'
          ? '已复制到剪贴板'
          : state === 'error'
            ? '复制失败，请手动选择文本后复制'
            : ''}
      </span>
    </button>
  );
}
