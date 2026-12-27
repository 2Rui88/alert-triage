import { useEffect, useRef, useState } from 'react';
import { NavLink, Outlet, useLocation } from 'react-router-dom';
import { useAuth } from '../auth/AuthContext';
import { describeError } from '../lib/errors';
import { getInitials } from '../lib/format';
import { roleLabel } from '../lib/labels';
import { PERMISSIONS, hasPermission } from '../lib/permissions';
import {
  NotificationsProvider,
  useNotifications,
} from '../notifications/NotificationsContext';
import { Alert } from './Alert';
import { Brand } from './Brand';
import { Icon } from './Icon';
import { NotificationsDrawer } from './NotificationsDrawer';
import { Spinner } from './Spinner';

function navClass({ isActive }: { isActive: boolean }): string {
  return ['nav-link', isActive ? 'nav-link--active' : ''].filter(Boolean).join(' ');
}

function ShellContent() {
  const { user, logout } = useAuth();
  const location = useLocation();
  const { unreadCount } = useNotifications();

  const [notificationsOpen, setNotificationsOpen] = useState(false);
  const [logoutPending, setLogoutPending] = useState(false);
  const [logoutError, setLogoutError] = useState<unknown>(null);
  const mainRef = useRef<HTMLElement>(null);
  const firstRenderRef = useRef(true);

  const canReadNotifications = hasPermission(user, PERMISSIONS.notificationsRead);
  const displayName = user?.display_name?.trim() || '当前用户';
  const roles = Array.isArray(user?.roles) ? user.roles : [];
  const roleText = roles.length > 0 ? roles.map(roleLabel).join(' · ') : '成员';
  const servicesText =
    user?.allowed_services === null || user?.allowed_services === undefined
      ? '租户内全部服务'
      : user.allowed_services.length > 0
        ? user.allowed_services.join('、')
        : '未授权任何服务';
  const userTitle = [
    displayName,
    user?.email?.trim() || '',
    `角色：${roleText}`,
    `租户：${user?.tenant_id?.trim() || '—'}`,
    `服务范围：${servicesText}`,
  ]
    .filter(Boolean)
    .join(' · ');

  // 路由切换：关闭抽屉、滚动到顶部并把焦点移到主内容区（首屏不抢焦点）。
  useEffect(() => {
    setNotificationsOpen(false);
    if (firstRenderRef.current) {
      firstRenderRef.current = false;
      return;
    }
    window.scrollTo({ top: 0, left: 0, behavior: 'auto' });
    mainRef.current?.focus({ preventScroll: true });
  }, [location.pathname]);

  const handleLogout = async () => {
    if (logoutPending) return;
    setLogoutPending(true);
    setLogoutError(null);
    try {
      await logout();
    } catch (error) {
      setLogoutError(error);
      setLogoutPending(false);
    }
  };

  return (
    <>
      <a className="skip-link" href="#main-content">
        跳到主要内容
      </a>
      <header className="site-header">
        <div className="site-header__inner">
          <Brand linked />
          <nav className="main-nav" aria-label="主导航">
            <NavLink to="/incidents" className={navClass}>
              <Icon name="activity" size={16} />
              事件中心
            </NavLink>
            {canReadNotifications ? (
              <NavLink to="/notifications" className={navClass}>
                <Icon name="bell" size={16} />
                通知
                {unreadCount > 0 ? (
                  <span className="nav-link__count" aria-label={`${unreadCount} 条未读`}>
                    {unreadCount > 99 ? '99+' : unreadCount}
                  </span>
                ) : null}
              </NavLink>
            ) : null}
          </nav>

          <div className="header-actions">
            {canReadNotifications ? (
              <button
                type="button"
                className="header-bell"
                onClick={() => setNotificationsOpen(true)}
                aria-label={
                  unreadCount > 0 ? `打开通知，${unreadCount} 条未读` : '打开通知，暂无未读'
                }
                aria-haspopup="dialog"
                aria-expanded={notificationsOpen}
                title="通知"
              >
                <Icon name="bell" size={20} />
                {unreadCount > 0 ? (
                  <span className="header-bell__badge" aria-hidden="true">
                    {unreadCount > 99 ? '99+' : unreadCount}
                  </span>
                ) : null}
              </button>
            ) : null}

            <div className="header-user" title={userTitle}>
              <span className="avatar" aria-hidden="true">
                {getInitials(user?.display_name)}
              </span>
              <span className="header-user__text">
                <span className="header-user__name">{displayName}</span>
                <span className="header-user__roles">{roleText}</span>
              </span>
            </div>

            <button
              type="button"
              className="btn btn--header"
              onClick={() => {
                void handleLogout();
              }}
              disabled={logoutPending}
              aria-label="退出登录"
              title="退出登录"
            >
              {logoutPending ? <Spinner size="sm" /> : <Icon name="logout" size={16} />}
              <span className="btn__label">{logoutPending ? '退出中…' : '退出登录'}</span>
            </button>
          </div>
        </div>
      </header>

      {logoutError ? (
        <div className="global-alert">
          <Alert
            tone="error"
            title="退出登录失败"
            action={
              <button
                type="button"
                className="btn btn--ghost btn--sm"
                onClick={() => setLogoutError(null)}
              >
                关闭
              </button>
            }
          >
            <p>{describeError(logoutError).message} 你仍处于登录状态，请稍后重试。</p>
          </Alert>
        </div>
      ) : null}

      <main id="main-content" ref={mainRef} tabIndex={-1} className="site-main">
        <Outlet />
      </main>

      <footer className="site-footer">
        <div className="site-footer__inner">
          <p className="site-footer__note">
            <Icon name="shield" size={15} />
            阶段 1 · 只读排障闭环：仅提供诊断、证据追溯与人工建议，不提供执行修复或审批入口。
          </p>
          <p className="site-footer__meta">
            报告分级：已确认 / 高度怀疑 / 证据不足 · 模型与工具内容均按纯文本展示 · 结论请结合人工判断
          </p>
        </div>
      </footer>

      {notificationsOpen ? (
        <NotificationsDrawer onClose={() => setNotificationsOpen(false)} />
      ) : null}
    </>
  );
}

/** 已登录应用外壳：页头导航、通知抽屉、用户信息、只读说明页脚与主内容 Outlet。 */
export function AppShell() {
  return (
    <NotificationsProvider>
      <ShellContent />
    </NotificationsProvider>
  );
}
