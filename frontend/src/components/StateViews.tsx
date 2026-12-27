import type { ReactNode } from 'react';
import { Link } from 'react-router-dom';
import { describeError, errorTrace } from '../lib/errors';
import { Brand } from './Brand';
import { Icon, type IconName } from './Icon';
import { Spinner } from './Spinner';

/* ------------------------------------------------------------------ */
/* 全屏加载 / 全屏错误（认证恢复等壳外场景）                            */
/* ------------------------------------------------------------------ */

export function FullPageLoading({ label = '正在加载…' }: { label?: string }) {
  return (
    <div className="fullpage" role="status" aria-live="polite">
      <div className="fullpage__card fullpage__card--quiet">
        <Brand />
        <div className="fullpage__loader">
          <Spinner size="lg" />
          <span>{label}</span>
        </div>
      </div>
    </div>
  );
}

export interface FullPageErrorProps {
  title: string;
  description?: string;
  error?: unknown;
  onRetry?: () => void;
}

export function FullPageError({ title, description, error, onRetry }: FullPageErrorProps) {
  const desc = describeError(error);
  const trace = errorTrace(error);
  return (
    <main id="main-content" className="fullpage">
      <div className="fullpage__card" role="alert">
        <Brand />
        <div className="fullpage__state">
          <span className="fullpage__state-icon" aria-hidden="true">
            <Icon name="wifi-off" size={26} />
          </span>
          <h1 className="fullpage__title">{title}</h1>
          {description ? <p className="fullpage__desc">{description}</p> : null}
          {error ? <p className="fullpage__error">{desc.message}</p> : null}
          {trace ? <p className="fullpage__trace">{trace}</p> : null}
          {onRetry ? (
            <button type="button" className="btn btn--primary" onClick={onRetry}>
              <Icon name="refresh" size={16} />
              重试
            </button>
          ) : null}
        </div>
      </div>
    </main>
  );
}

/* ------------------------------------------------------------------ */
/* 内联加载                                                            */
/* ------------------------------------------------------------------ */

export function InlineLoader({ label = '正在加载…' }: { label?: string }) {
  return (
    <div className="inline-loader" role="status" aria-live="polite">
      <Spinner size="md" />
      <span>{label}</span>
    </div>
  );
}

/* ------------------------------------------------------------------ */
/* 页面/区块状态面板                                                   */
/* ------------------------------------------------------------------ */

export type StateTone = 'empty' | 'error' | 'forbidden' | 'notfound' | 'info';

const STATE_ICONS: Record<StateTone, IconName> = {
  empty: 'inbox',
  error: 'alert-triangle',
  forbidden: 'lock',
  notfound: 'search',
  info: 'info',
};

export interface StatePanelProps {
  tone?: StateTone;
  icon?: IconName;
  title: string;
  description?: ReactNode;
  details?: ReactNode;
  actions?: ReactNode;
  headingAs?: 'h1' | 'h2' | 'h3';
  compact?: boolean;
  className?: string;
}

export function StatePanel({
  tone = 'info',
  icon,
  title,
  description,
  details,
  actions,
  headingAs = 'h2',
  compact = false,
  className,
}: StatePanelProps) {
  const Heading = headingAs;
  const classes = [
    'state-panel',
    `state-panel--${tone}`,
    compact ? 'state-panel--compact' : '',
    className,
  ]
    .filter(Boolean)
    .join(' ');
  return (
    <div className={classes} role={tone === 'error' ? 'alert' : undefined}>
      <span className="state-panel__icon" aria-hidden="true">
        <Icon name={icon ?? STATE_ICONS[tone]} size={compact ? 20 : 26} />
      </span>
      <div className="state-panel__body">
        <Heading className="state-panel__title">{title}</Heading>
        {description ? <div className="state-panel__desc">{description}</div> : null}
        {details ? <div className="state-panel__details">{details}</div> : null}
        {actions ? <div className="state-panel__actions">{actions}</div> : null}
      </div>
    </div>
  );
}

export interface ErrorStateProps {
  title?: string;
  description?: ReactNode;
  error?: unknown;
  onRetry?: () => void;
  actions?: ReactNode;
  headingAs?: 'h1' | 'h2' | 'h3';
  compact?: boolean;
  className?: string;
}

/** 加载失败面板：文案 + 错误码/请求 ID + 重试。 */
export function ErrorState({
  title = '加载失败',
  description,
  error,
  onRetry,
  actions,
  headingAs = 'h2',
  compact = false,
  className,
}: ErrorStateProps) {
  const trace = error ? errorTrace(error) : null;
  const fallback = error ? describeError(error).message : null;
  return (
    <StatePanel
      tone="error"
      icon="alert-triangle"
      title={title}
      headingAs={headingAs}
      compact={compact}
      className={className}
      description={
        <>
          {description ?? <p>{fallback ?? '请求没有成功完成，请稍后重试。'}</p>}
          {description && fallback ? <p className="state-panel__hint">{fallback}</p> : null}
        </>
      }
      details={trace ? <p className="state-meta">{trace}</p> : null}
      actions={
        <>
          {onRetry ? (
            <button type="button" className="btn btn--primary" onClick={onRetry}>
              <Icon name="refresh" size={15} />
              重试
            </button>
          ) : null}
          {actions}
        </>
      }
    />
  );
}

export interface ForbiddenStateProps {
  title?: string;
  description?: ReactNode;
  error?: unknown;
  actions?: ReactNode;
  headingAs?: 'h1' | 'h2' | 'h3';
  className?: string;
}

export function ForbiddenState({
  title = '无权访问',
  description = '当前账号没有访问该内容所需的权限。请确认你使用的账号或角色；如权限刚被调整，请重新登录后再试。',
  error,
  actions,
  headingAs = 'h2',
  className,
}: ForbiddenStateProps) {
  const trace = error ? errorTrace(error) : null;
  return (
    <StatePanel
      tone="forbidden"
      icon="lock"
      title={title}
      headingAs={headingAs}
      className={className}
      description={<p>{description}</p>}
      details={trace ? <p className="state-meta">{trace}</p> : null}
      actions={
        actions ?? (
          <Link to="/incidents" className="btn btn--secondary">
            <Icon name="arrow-left" size={15} />
            返回事件中心
          </Link>
        )
      }
    />
  );
}

export interface NotFoundStateProps {
  title?: string;
  description?: ReactNode;
  actions?: ReactNode;
  headingAs?: 'h1' | 'h2' | 'h3';
  className?: string;
}

export function NotFoundState({
  title = '未找到该事件',
  description = '该事件可能不存在、已被合并，或当前账号没有访问权限。请返回事件中心重新选择。',
  actions,
  headingAs = 'h2',
  className,
}: NotFoundStateProps) {
  return (
    <StatePanel
      tone="notfound"
      icon="search"
      title={title}
      headingAs={headingAs}
      className={className}
      description={<p>{description}</p>}
      actions={
        actions ?? (
          <Link to="/incidents" className="btn btn--secondary">
            <Icon name="arrow-left" size={15} />
            返回事件中心
          </Link>
        )
      }
    />
  );
}
