import { Link } from 'react-router-dom';

export function BrandMark({ size = 32 }: { size?: number }) {
  return (
    <svg
      xmlns="http://www.w3.org/2000/svg"
      viewBox="0 0 32 32"
      width={size}
      height={size}
      className="brand-mark"
      aria-hidden="true"
      focusable="false"
    >
      <rect width="32" height="32" rx="8" fill="#0b2239" />
      <path
        d="M4.6 19.6c3.5-6.3 8-9.4 13.5-9.4 3 0 5.8.8 8.3 2.4"
        fill="none"
        stroke="#5eead4"
        strokeWidth="2.5"
        strokeLinecap="round"
      />
      <path
        d="M8.2 24.6c2.7-4.6 6.4-6.9 10.9-6.9 2.3 0 4.4.5 6.2 1.6"
        fill="none"
        stroke="#7dd3fc"
        strokeWidth="2.5"
        strokeLinecap="round"
      />
      <circle cx="22.4" cy="9.4" r="2.7" fill="#fbbf24" />
    </svg>
  );
}

export interface BrandProps {
  /** 是否作为链接回到事件中心（已登录时的页头使用）。 */
  linked?: boolean;
  compact?: boolean;
  className?: string;
}

/** 品牌标识：观澜 · 告警排障工作台。 */
export function Brand({ linked = false, compact = false, className }: BrandProps) {
  const content = (
    <>
      <BrandMark size={compact ? 30 : 34} />
      <span className="brand-text">
        <span className="brand-name">观澜</span>
        {!compact && (
          <span className="brand-sub">
            <span className="brand-divider" aria-hidden="true" />
            告警排障工作台
          </span>
        )}
      </span>
    </>
  );
  const classes = ['brand', className].filter(Boolean).join(' ');
  if (linked) {
    return (
      <Link to="/incidents" className={`${classes} brand--link`} aria-label="观澜 · 告警排障工作台，返回事件中心">
        {content}
      </Link>
    );
  }
  return <div className={classes}>{content}</div>;
}
