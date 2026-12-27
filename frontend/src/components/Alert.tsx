import type { ReactNode } from 'react';
import { describeError, errorTrace } from '../lib/errors';
import { Icon, type IconName } from './Icon';

export type AlertTone = 'error' | 'warning' | 'success' | 'info';

const ALERT_ICONS: Record<AlertTone, IconName> = {
  error: 'alert-circle',
  warning: 'alert-triangle',
  success: 'check-circle',
  info: 'info',
};

export interface AlertProps {
  tone?: AlertTone;
  title?: ReactNode;
  children?: ReactNode;
  action?: ReactNode;
  className?: string;
}

export function Alert({ tone = 'info', title, children, action, className }: AlertProps) {
  const classes = ['alert', `alert--${tone}`, className].filter(Boolean).join(' ');
  return (
    <div className={classes} role={tone === 'error' ? 'alert' : 'status'}>
      <Icon name={ALERT_ICONS[tone]} size={18} className="alert__icon" />
      <div className="alert__body">
        {title ? <p className="alert__title">{title}</p> : null}
        {children ? <div className="alert__text">{children}</div> : null}
      </div>
      {action ? <div className="alert__action">{action}</div> : null}
    </div>
  );
}

export interface ErrorAlertProps {
  error: unknown;
  title?: string;
  action?: ReactNode;
  className?: string;
  /** 用自定义文案替代服务端 message（用于不想暴露技术细节的场合）。 */
  message?: string;
}

/** 统一呈现 API/网络错误：主文案 + 可选错误码/请求 ID。 */
export function ErrorAlert({ error, title, action, className, message }: ErrorAlertProps) {
  const description = describeError(error);
  const trace = errorTrace(error);
  return (
    <Alert
      tone="error"
      title={title ?? message ?? description.message}
      action={action}
      className={className}
    >
      {title || message ? <p>{message ?? description.message}</p> : null}
      {trace ? <p className="alert__trace">{trace}</p> : null}
    </Alert>
  );
}
