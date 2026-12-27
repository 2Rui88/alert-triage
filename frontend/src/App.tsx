import { Navigate, Route, Routes } from 'react-router-dom';
import { AuthProvider } from './auth/AuthContext';
import { RequireAuth } from './auth/RequireAuth';
import { AppShell } from './components/AppShell';
import { IncidentDetailPage } from './pages/IncidentDetailPage';
import { IncidentsPage } from './pages/IncidentsPage';
import { LoginPage } from './pages/LoginPage';
import { NotFoundPage } from './pages/NotFoundPage';
import { NotificationsPage } from './pages/NotificationsPage';

/**
 * 应用路由：
 * - `/login` 公开登录页（OIDC 或开发用户）；
 * - `/incidents`、`/incidents/:id`、`/notifications` 需登录，并共用 AppShell（通知抽屉、用户信息、登出）；
 * - `/` 重定向到事件中心；其余路径显示 404。
 *
 * 注意：`AuthProvider` 依赖 Router 上下文，因此 `<BrowserRouter>` 由 `main.tsx` 提供，
 * 测试可使用 `<MemoryRouter>` 包裹 `<App />`。
 */
export function App() {
  return (
    <AuthProvider>
      <Routes>
        <Route path="/login" element={<LoginPage />} />
        <Route element={<RequireAuth />}>
          <Route element={<AppShell />}>
            <Route path="/incidents" element={<IncidentsPage />} />
            <Route path="/incidents/:id" element={<IncidentDetailPage />} />
            <Route path="/notifications" element={<NotificationsPage />} />
          </Route>
        </Route>
        <Route path="/" element={<Navigate to="/incidents" replace />} />
        <Route path="*" element={<NotFoundPage />} />
      </Routes>
    </AuthProvider>
  );
}

export default App;
