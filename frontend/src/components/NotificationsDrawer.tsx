import { Link } from 'react-router-dom';
import { formatUpdatedAt } from '../lib/format';
import { useNotifications } from '../notifications/NotificationsContext';
import { Alert } from './Alert';
import { Drawer } from './Drawer';
import { Icon } from './Icon';
import { NotificationList } from './NotificationList';
import { Spinner } from './Spinner';
import { ErrorState, StatePanel } from './StateViews';

const TITLE_ID = 'notifications-drawer-title';
const PANEL_LIMIT = 20;

export interface NotificationsDrawerProps {
  onClose: () => void;
}

function NotificationSkeleton() {
  return (
    <div className="notification-skeleton" role="status" aria-live="polite">
      <span className="sr-only">正在加载通知…</span>
      {[0, 1, 2].map((index) => (
        <div key={index} className="notification-skeleton__row">
          <div className="skeleton skeleton--line skeleton--medium" />
          <div className="skeleton skeleton--line skeleton--short" />
          <div className="skeleton skeleton--line skeleton--tiny" />
        </div>
      ))}
    </div>
  );
}

/** 顶部铃铛打开的通知抽屉：最近 20 条，支持刷新、单条已读与全部已读。 */
export function NotificationsDrawer({ onClose }: NotificationsDrawerProps) {
  const {
    items,
    unreadCount,
    loading,
    refreshing,
    error,
    lastUpdatedAt,
    markingIds,
    markingAll,
    actionError,
    canMarkRead,
    refresh,
    markRead,
    markAllRead,
    clearActionError,
  } = useNotifications();

  const panelItems = items.slice(0, PANEL_LIMIT);

  const header = (
    <div>
      <p className="eyebrow">NOTIFICATIONS</p>
      <h2 id={TITLE_ID} className="dialog__title">
        通知
        {unreadCount > 0 ? (
          <span className="unread-count-inline" aria-label={`${unreadCount} 条未读`}>
            {unreadCount} 条未读
          </span>
        ) : (
          <span className="unread-count-inline unread-count-inline--zero">全部已读</span>
        )}
      </h2>
    </div>
  );

  const actions = (
    <>
      <button
        type="button"
        className="icon-btn"
        onClick={() => {
          void refresh();
        }}
        aria-label="刷新通知"
        title="刷新通知"
        disabled={refreshing || loading}
      >
        {refreshing ? <Spinner size="md" /> : <Icon name="refresh" size={18} />}
      </button>
      {canMarkRead && unreadCount > 0 ? (
        <button
          type="button"
          className="btn btn--secondary btn--sm"
          onClick={() => {
            void markAllRead();
          }}
          disabled={markingAll || refreshing}
          aria-label="将全部未读通知标为已读"
        >
          {markingAll ? <Spinner size="sm" /> : <Icon name="check" size={14} />}
          {markingAll ? '标记中…' : '全部已读'}
        </button>
      ) : null}
    </>
  );

  return (
    <Drawer
      titleId={TITLE_ID}
      onClose={onClose}
      header={header}
      actions={actions}
      size="sm"
      className="drawer--notifications"
      closeLabel="关闭通知"
    >
      {actionError ? (
        <Alert
          tone="error"
          title="操作未完成"
          action={
            <button type="button" className="btn btn--ghost btn--sm" onClick={clearActionError}>
              关闭
            </button>
          }
        >
          <p>{actionError}</p>
        </Alert>
      ) : null}

      {error && items.length > 0 ? (
        <Alert
          tone="warning"
          title="通知刷新失败"
          action={
            <button
              type="button"
              className="btn btn--secondary btn--sm"
              onClick={() => {
                void refresh();
              }}
            >
              重试
            </button>
          }
        >
          <p>当前显示的是上次成功加载的通知，可能不是最新状态。</p>
        </Alert>
      ) : null}

      {loading && items.length === 0 ? (
        <NotificationSkeleton />
      ) : error && items.length === 0 ? (
        <ErrorState
          compact
          title="通知加载失败"
          description={<p>没有成功获取通知列表，请稍后重试。事件与报告不受影响。</p>}
          error={error}
          onRetry={() => {
            void refresh();
          }}
        />
      ) : items.length === 0 ? (
        <StatePanel
          compact
          tone="empty"
          icon="inbox"
          title="暂无通知"
          description={<p>有新的报告或事件动态时，会在这里提醒你。</p>}
        />
      ) : (
        <>
          <NotificationList
            items={panelItems}
            markingIds={markingIds}
            canMarkRead={canMarkRead}
            onMarkRead={(id) => {
              void markRead(id);
            }}
            onNavigate={onClose}
            compact
          />
          {items.length > PANEL_LIMIT ? (
            <p className="muted-text notifications-more-hint">
              这里仅显示最近 {PANEL_LIMIT} 条通知，请前往通知中心查看全部。
            </p>
          ) : null}
          <div className="drawer-footer">
            <Link to="/notifications" className="btn btn--secondary btn--block" onClick={onClose}>
              查看全部通知
              <Icon name="arrow-right" size={15} />
            </Link>
            <p className="muted-text">
              仅展示当前账号有权访问的事件通知
              {lastUpdatedAt ? ` · 更新于 ${formatUpdatedAt(lastUpdatedAt)}` : ''}。
            </p>
          </div>
        </>
      )}
    </Drawer>
  );
}
