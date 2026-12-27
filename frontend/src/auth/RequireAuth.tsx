import { Navigate, Outlet, useLocation } from 'react-router-dom';
import { FullPageError, FullPageLoading } from '../components/StateViews';
import { nextFromLocation } from '../lib/safeNext';
import { useAuth } from './AuthContext';

/**
 * 受保护路由：加载中显示恢复态；未登录跳转 /login 并携带白名单内的 next；
 * 会话恢复失败（非 401）显示错误与重试，而不是误报“未登录”。
 */
export function RequireAuth() {
  const { status, error, retry } = useAuth();
  const location = useLocation();

  if (status === 'loading') {
    return <FullPageLoading label="正在恢复登录状态…" />;
  }
  if (status === 'error') {
    return (
      <FullPageError
        title="无法确认登录状态"
        description="与服务的会话校验没有成功完成，这不代表你已退出登录。请稍后重试；如持续失败，请联系值班管理员。"
        error={error}
        onRetry={retry}
      />
    );
  }
  if (status !== 'authenticated') {
    const next = nextFromLocation(location);
    return (
      <Navigate
        to={`/login?next=${encodeURIComponent(next)}`}
        replace
        state={{ reason: 'auth_required' }}
      />
    );
  }
  return <Outlet />;
}
