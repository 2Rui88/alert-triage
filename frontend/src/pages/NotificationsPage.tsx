import { useMemo, useState } from 'react';
import { Link } from 'react-router-dom';
import { Alert } from '../components/Alert';
import { Icon } from '../components/Icon';
import { NotificationList } from '../components/NotificationList';
import { Spinner } from '../components/Spinner';
import { ErrorState, ForbiddenState, StatePanel } from '../components/StateViews';
import { useDocumentTitle } from '../hooks/useDocumentTitle';
import { formatUpdatedAt } from '../lib/format';
import { useNotifications } from '../notifications/NotificationsContext';

type NotificationFilter = 'all' | 'unread';

function NotificationPageSkeleton() {
  return (
    <div className="notification-skeleton" role="status" aria-live="polite">
      <span className="sr-only">正在加载通知…</span>
      {[0, 1, 2, 3].map((index) => (
        <div key={index} className="notification-skeleton__row">
          <div className="skeleton skeleton--line skeleton--medium" />
          <div className="skeleton skeleton--line skeleton--short" />
          <div className="skeleton skeleton--line skeleton--tiny" />
        </div>
      ))}
    </div>
  );
}

/**
 * 通知中心：展示站内通知（全部/未读筛选）、单条已读、全部已读与刷新。
 * 数据来自 NotificationsProvider（每 45 秒轮询、页面可见时刷新）；只读事件通知，
 * 不包含任何执行或审批入口。
 */
export function NotificationsPage() {
  useDocumentTitle('通知中心');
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
    available,
    refresh,
    markRead,
    markAllRead,
    clearActionError,
  } = useNotifications();

  const [filter, setFilter] = useState<NotificationFilter>('all');

  const visibleItems = useMemo(
    () => (filter === 'unread' ? items.filter((item) => !item.read_at) : items),
    [filter, items],
  );

  const updatedLabel = lastUpdatedAt ? `更新于 ${formatUpdatedAt(lastUpdatedAt)}` : '';

  if (!available) {
    return (
      <div className="container page">
        <div className="page-head">
          <div className="page-head__text">
            <p className="eyebrow">NOTIFICATIONS</p>
            <h1 className="page-title">通知中心</h1>
          </div>
        </div>
        <div className="state-card">
          <ForbiddenState
            headingAs="h2"
            title="无权查看通知"
            description="当前账号没有查看站内通知所需的权限（notifications:read）。如需查看与事件相关的通知，请联系管理员或切换账号。"
            actions={
              <Link to="/incidents" className="btn btn--secondary">
                <Icon name="arrow-left" size={15} />
                返回事件中心
              </Link>
            }
          />
        </div>
      </div>
    );
  }

  const showInitialSkeleton = loading && items.length === 0;
  const showInitialError = Boolean(error) && items.length === 0 && !loading;

  return (
    <div className="container page notifications-page">
      <div className="page-head">
        <div className="page-head__text">
          <p className="eyebrow">NOTIFICATIONS</p>
          <h1 className="page-title">通知中心</h1>
          <p className="page-desc">
            汇总与你有权访问的事件相关的站内通知（如报告发布、调查状态变化）。点击通知可跳转到对应事件；标记已读不会修改事件或报告内容。
          </p>
        </div>
        <div className="page-head__actions">
          {updatedLabel ? <span className="updated-at">{updatedLabel}</span> : null}
          <button
            type="button"
            className="btn btn--secondary"
            onClick={() => {
              void refresh();
            }}
            disabled={refreshing || loading || markingAll}
            aria-label="刷新通知"
          >
            {refreshing || loading ? <Spinner size="sm" /> : <Icon name="refresh" size={16} />}
            {refreshing ? '刷新中…' : '刷新'}
          </button>
          {canMarkRead && unreadCount > 0 ? (
            <button
              type="button"
              className="btn btn--primary"
              onClick={() => {
                void markAllRead();
              }}
              disabled={markingAll || refreshing}
              aria-label="将全部未读通知标为已读"
            >
              {markingAll ? <Spinner size="sm" /> : <Icon name="check" size={15} />}
              {markingAll ? '标记中…' : '全部已读'}
            </button>
          ) : null}
        </div>
      </div>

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
          <p>当前显示的是上次成功加载的通知，可能不是最新状态。事件与报告不受影响。</p>
        </Alert>
      ) : null}

      <div className="notif-toolbar">
        <div className="notif-tabs" role="group" aria-label="通知筛选">
          <button
            type="button"
            className={`notif-tab ${filter === 'all' ? 'notif-tab--active' : ''}`}
            aria-pressed={filter === 'all'}
            onClick={() => setFilter('all')}
          >
            全部通知
            <span className="notif-tab__count">{items.length}</span>
          </button>
          <button
            type="button"
            className={`notif-tab ${filter === 'unread' ? 'notif-tab--active' : ''}`}
            aria-pressed={filter === 'unread'}
            onClick={() => setFilter('unread')}
          >
            未读
            <span className="notif-tab__count">{unreadCount}</span>
          </button>
        </div>
        <p className="notif-toolbar__hint">
          <Icon name="shield" size={14} />
          仅展示当前账号有权访问的事件通知
          {lastUpdatedAt ? ` · 更新于 ${formatUpdatedAt(lastUpdatedAt)}` : ''}
        </p>
      </div>

      <section className="card list-card notif-panel" aria-label="通知列表" aria-busy={loading}>
        {showInitialSkeleton ? (
          <NotificationPageSkeleton />
        ) : showInitialError ? (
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
            tone="empty"
            icon="inbox"
            title="暂无通知"
            description={
              <p>有新的报告发布或事件动态时，会在这里提醒你。你可以在事件中心查看当前事件与调查状态。</p>
            }
            actions={
              <>
                <Link to="/incidents" className="btn btn--primary">
                  <Icon name="activity" size={15} />
                  前往事件中心
                </Link>
                <button
                  type="button"
                  className="btn btn--secondary"
                  onClick={() => {
                    void refresh();
                  }}
                  disabled={refreshing}
                >
                  <Icon name="refresh" size={15} />
                  刷新通知
                </button>
              </>
            }
          />
        ) : visibleItems.length === 0 ? (
          <StatePanel
            tone="empty"
            icon="check-circle"
            title="没有未读通知"
            description={<p>所有通知都已读。可以切换到“全部通知”查看历史记录。</p>}
            actions={
              <button
                type="button"
                className="btn btn--secondary"
                onClick={() => setFilter('all')}
              >
                查看全部通知
              </button>
            }
          />
        ) : (
          <NotificationList
            items={visibleItems}
            markingIds={markingIds}
            canMarkRead={canMarkRead}
            onMarkRead={(id) => {
              void markRead(id);
            }}
          />
        )}
      </section>

      {!canMarkRead && items.length > 0 ? (
        <p className="detail-note">
          <Icon name="lock" size={15} />
          当前账号没有标记通知已读的权限（notifications:mark_read）；你仍可查看通知并跳转到对应事件。
        </p>
      ) : null}
    </div>
  );
}

export default NotificationsPage;
