import {
  createContext,
  useCallback,
  useContext,
  useEffect,
  useMemo,
  useRef,
  useState,
  type ReactNode,
} from 'react';
import { useLocation, useNavigate } from 'react-router-dom';
import * as api from '../api/endpoints';
import {
  ApiError,
  isAbortError,
  isApiError,
  setCsrfToken,
  setUnauthorizedHandler,
} from '../api/http';
import type { AuthConfig, SessionUser, SessionView } from '../api/types';
import { startOidcLogin } from '../lib/navigation';
import { nextFromLocation } from '../lib/safeNext';

export type AuthStatus = 'loading' | 'authenticated' | 'unauthenticated' | 'error';

export interface AuthContextValue {
  status: AuthStatus;
  session: SessionView | null;
  user: SessionUser | null;
  config: AuthConfig | null;
  error: unknown;
  /** 会话失效等提示，由登录页展示；登录成功后清空。 */
  authNotice: string | null;
  loginWithDevUser: (userId: string) => Promise<SessionView>;
  loginWithOidc: (next: string | null | undefined) => void;
  logout: () => Promise<void>;
  retry: () => void;
}

const AuthContext = createContext<AuthContextValue | null>(null);

function isValidSession(value: unknown): value is SessionView {
  if (typeof value !== 'object' || value === null) return false;
  const candidate = value as { user?: unknown };
  return typeof candidate.user === 'object' && candidate.user !== null;
}

export function AuthProvider({ children }: { children: ReactNode }) {
  const navigate = useNavigate();
  const location = useLocation();
  const [status, setStatus] = useState<AuthStatus>('loading');
  const [session, setSession] = useState<SessionView | null>(null);
  const [config, setConfig] = useState<AuthConfig | null>(null);
  const [error, setError] = useState<unknown>(null);
  const [authNotice, setAuthNotice] = useState<string | null>(null);
  const [bootNonce, setBootNonce] = useState(0);

  const locationRef = useRef(location);
  locationRef.current = location;
  const navigateRef = useRef(navigate);
  navigateRef.current = navigate;

  const applyAuthenticatedSession = useCallback((nextSession: SessionView) => {
    setCsrfToken(nextSession.csrf_token ?? null);
    setSession(nextSession);
    setStatus('authenticated');
    setError(null);
    setAuthNotice(null);
  }, []);

  // 启动/重试时并行探测公开的 auth config 与当前会话。
  useEffect(() => {
    const controller = new AbortController();
    let cancelled = false;

    setStatus('loading');
    setError(null);

    async function boot() {
      const [configResult, sessionResult] = await Promise.allSettled([
        api.getAuthConfig(controller.signal),
        api.getSession(controller.signal),
      ]);
      if (cancelled) return;

      const loadedConfig = configResult.status === 'fulfilled' ? configResult.value : null;

      if (sessionResult.status === 'fulfilled') {
        if (!isValidSession(sessionResult.value)) {
          setConfig(loadedConfig);
          setError(
            new ApiError({
              status: 200,
              code: 'INVALID_RESPONSE',
              message: '会话数据格式异常，请重试或重新登录。',
            }),
          );
          setStatus('error');
          return;
        }
        setConfig(loadedConfig);
        applyAuthenticatedSession(sessionResult.value);
        return;
      }

      const sessionError = sessionResult.reason;
      if (isAbortError(sessionError)) return;

      if (isApiError(sessionError) && sessionError.status === 401) {
        // 未登录是正常状态；但登录页还需要 auth config 才能展示登录方式。
        if (configResult.status === 'fulfilled') {
          setConfig(loadedConfig);
          setCsrfToken(null);
          setSession(null);
          setStatus('unauthenticated');
        } else {
          setConfig(null);
          setError(configResult.reason);
          setStatus('error');
        }
        return;
      }

      setConfig(loadedConfig);
      setError(sessionError);
      setStatus('error');
    }

    void boot().catch((bootError: unknown) => {
      if (cancelled || isAbortError(bootError)) return;
      setError(bootError);
      setStatus('error');
    });

    return () => {
      cancelled = true;
      controller.abort();
    };
  }, [bootNonce, applyAuthenticatedSession]);

  // 注册全局 401 处理器：清空会话并带 next 跳转登录（只保留站内事件/通知路径）。
  useEffect(() => {
    const cleanup = setUnauthorizedHandler(() => {
      const current = locationRef.current;
      setCsrfToken(null);
      setSession(null);
      setError(null);
      setAuthNotice('session_expired');
      setStatus('unauthenticated');
      if (current.pathname !== '/login') {
        const next = nextFromLocation(current);
        navigateRef.current(`/login?next=${encodeURIComponent(next)}`, {
          replace: true,
          state: { reason: 'session_expired' },
        });
      }
    });
    return cleanup;
  }, []);

  const loginWithDevUser = useCallback(
    async (userId: string): Promise<SessionView> => {
      const nextSession = await api.devLogin(userId);
      if (!isValidSession(nextSession)) {
        throw new ApiError({
          status: 200,
          code: 'INVALID_RESPONSE',
          message: '登录响应异常，请稍后重试。',
        });
      }
      applyAuthenticatedSession(nextSession);
      return nextSession;
    },
    [applyAuthenticatedSession],
  );

  const loginWithOidc = useCallback((next: string | null | undefined) => {
    startOidcLogin(next);
  }, []);

  const logout = useCallback(async () => {
    try {
      await api.logout();
    } catch (logoutError) {
      // 会话已失效时退出视为成功：全局 401 处理器会完成清理与跳转。
      if (!(isApiError(logoutError) && logoutError.status === 401)) {
        throw logoutError;
      }
    }
    setCsrfToken(null);
    setSession(null);
    setError(null);
    // 即使 RequireAuth 的兜底重定向先于本次导航生效，登录页也能据 authNotice 展示“已安全退出”。
    setAuthNotice('logged_out');
    setStatus('unauthenticated');
    navigate('/login', { replace: true, state: { reason: 'logged_out' } });
  }, [navigate]);

  const retry = useCallback(() => {
    setBootNonce((value) => value + 1);
  }, []);

  const value = useMemo<AuthContextValue>(
    () => ({
      status,
      session,
      user: session?.user ?? null,
      config,
      error,
      authNotice,
      loginWithDevUser,
      loginWithOidc,
      logout,
      retry,
    }),
    [
      status,
      session,
      config,
      error,
      authNotice,
      loginWithDevUser,
      loginWithOidc,
      logout,
      retry,
    ],
  );

  return <AuthContext.Provider value={value}>{children}</AuthContext.Provider>;
}

// eslint-disable-next-line react-refresh/only-export-components
export function useAuth(): AuthContextValue {
  const context = useContext(AuthContext);
  if (!context) {
    throw new Error('useAuth 必须在 AuthProvider 内使用');
  }
  return context;
}
