import { Link } from 'react-router-dom';
import type { NotificationView } from '../api/types';
import { formatDateTimeFull, formatRelativeTime } from '../lib/format';
import { notificationTarget } from '../lib/labels';
import { Icon } from './Icon';
import { Spinner } from './Spinner';

export interface NotificationItemViewProps {
  notification: NotificationView;
  marking: boolean;
  canMarkRead: boolean;
  onMarkRead: (id: string) => void;
  onNavigate?: () => void;
  compact?: boolean;
}

/** 单条站内通知：未读圆点、标题链接（点击即标为已读）、摘要、事件编号与“标为已读”。 */
export function NotificationItemView({
  notification,
  marking,
  canMarkRead,
  onMarkRead,
  onNavigate,
  compact = false,
}: NotificationItemViewProps) {
  const unread = !notification.read_at;
  const target = notificationTarget(notification.link, notification.incident_id);
  const title = notification.title?.trim() || '事件通知';
  const summary = notification.summary?.trim() || '';
  const statusLabel = notification.status_label?.trim() || '';
  const incidentNumber = notification.incident_number?.trim() || '';

  return (
    <li
      className={[
        'notification-item',
        unread ? 'notification-item--unread' : '',
        compact ? 'notification-item--compact' : '',
      ]
        .filter(Boolean)
        .join(' ')}
    >
      <div className="notification-item__main">
        <div className="notification-item__top">
          <span className="notification-item__dot-wrap" aria-hidden="true">
            {unread ? <span className="notification-item__dot" /> : <Icon name="check" size={13} />}
          </span>
          <Link
            to={target}
            className="notification-item__title-link"
            onClick={() => {
              if (unread && canMarkRead) onMarkRead(notification.id);
              onNavigate?.();
            }}
          >
            {unread ? <span className="sr-only">未读通知：</span> : null}
            {title}
          </Link>
          {unread ? <span className="badge badge--info badge--sm">未读</span> : null}
        </div>

        {summary ? <p className="notification-item__summary">{summary}</p> : null}

        <div className="notification-item__meta">
          {incidentNumber ? <span className="mono notification-item__number">{incidentNumber}</span> : null}
          {statusLabel ? (
            <span className="badge badge--neutral badge--sm">{statusLabel}</span>
          ) : null}
          {notification.created_at ? (
            <time
              dateTime={notification.created_at}
              title={formatDateTimeFull(notification.created_at)}
              className="notification-item__time"
            >
              {formatDateTimeFull(notification.created_at)} · {formatRelativeTime(notification.created_at)}
            </time>
          ) : null}
        </div>
      </div>

      <div className="notification-item__actions">
        {unread ? (
          canMarkRead ? (
            <button
              type="button"
              className="btn btn--secondary btn--sm"
              onClick={() => onMarkRead(notification.id)}
              disabled={marking}
            >
              {marking ? <Spinner size="sm" /> : <Icon name="check" size={14} />}
              {marking ? '标记中…' : '标为已读'}
            </button>
          ) : null
        ) : (
          <span className="notification-item__read-state">
            <Icon name="check" size={13} />
            已读
          </span>
        )}
      </div>
    </li>
  );
}

export interface NotificationListProps {
  items: NotificationView[];
  markingIds: ReadonlySet<string>;
  canMarkRead: boolean;
  onMarkRead: (id: string) => void;
  onNavigate?: () => void;
  compact?: boolean;
}

export function NotificationList({
  items,
  markingIds,
  canMarkRead,
  onMarkRead,
  onNavigate,
  compact = false,
}: NotificationListProps) {
  return (
    <ul className={`notification-list ${compact ? 'notification-list--compact' : ''}`} aria-label="通知列表">
      {items.map((notification) => (
        <NotificationItemView
          key={notification.id}
          notification={notification}
          marking={markingIds.has(notification.id)}
          canMarkRead={canMarkRead}
          onMarkRead={onMarkRead}
          onNavigate={onNavigate}
          compact={compact}
        />
      ))}
    </ul>
  );
}
