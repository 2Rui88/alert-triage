export interface SpinnerProps {
  size?: 'sm' | 'md' | 'lg';
  className?: string;
}

/** 纯 CSS 旋转指示器；仅视觉，需要朗读的状态请放在相邻文本或 role=status 容器中。 */
export function Spinner({ size = 'md', className }: SpinnerProps) {
  const classes = ['spinner', `spinner--${size}`, className].filter(Boolean).join(' ');
  return <span className={classes} aria-hidden="true" />;
}
