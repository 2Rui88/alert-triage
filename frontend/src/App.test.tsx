import { screen, waitFor } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import { describe, expect, it } from 'vitest';
import type { SessionView } from './api/types';
import {
  apiError,
  DEV_AUTH_CONFIG,
  detailResponse,
  INCIDENT_ID,
  installFetch,
  makeIncidentDetail,
  makeSession,
  makeTimeline,
  type ApiHandler,
  type RecordedRequest,
} from './test/fakeApi';
import { renderApp } from './test/renderApp';

/** 可变的登录态假后端：auth 两个探针 + 登录 + 事件/通知读接口。 */
function makeBackend(initial: SessionView | null) {
  let session = initial;
  let listStatus: number | null = null;
  let logoutFails = false;
  const handler: ApiHandler = (request: RecordedRequest) => {
    if (request.method === 'GET' && request.path === '/auth/config') {
      return { body: DEV_AUTH_CONFIG };
    }
    if (request.method === 'GET' && request.path === '/auth/session') {
      return session
        ? { body: session }
        : apiError(401, 'AUTHENTICATION_REQUIRED', 'Authentication is required', 'req-auth');
    }
    if (request.method === 'POST' && request.path === '/auth/dev/login') {
      const body = request.body as { user_id?: string };
      const role = body?.user_id === 'dev-viewer' ? 'viewer' : body?.user_id === 'dev-admin' ? 'admin' : 'responder';
      session = makeSession(role);
      return { body: session };
    }
    if (request.method === 'POST' && request.path === '/auth/logout') {
      if (logoutFails) return apiError(500, 'INTERNAL_ERROR', '退出服务暂时不可用');
      session = null;
      return { status: 204 };
    }
    if (request.method === 'GET' && request.path === '/incidents') {
      if (listStatus !== null) {
        return apiError(listStatus, listStatus === 403 ? 'FORBIDDEN' : 'INTERNAL_ERROR', '无法读取事件列表');
      }
      return { body: { items: [makeIncidentDetail()], next_cursor: null } };
    }
    if (request.method === 'GET' && request.path === `/incidents/${INCIDENT_ID}`) {
      return { body: detailResponse(makeIncidentDetail()) };
    }
    if (request.method === 'GET' && request.path === `/incidents/${INCIDENT_ID}/timeline`) {
      return { body: { items: makeTimeline() } };
    }
    if (request.method === 'GET' && request.path === '/notifications') {
      return { body: { items: [], unread_count: 0 } };
    }
    return undefined;
  };
  return {
    handler,
    reset: () => {
      session = initial;
      listStatus = null;
      logoutFails = false;
    },
    setSession: (next: SessionView | null) => {
      session = next;
    },
    setListStatus: (status: number | null) => {
      listStatus = status;
    },
    setLogoutFails: (value: boolean) => {
      logoutFails = value;
    },
  };
}

describe('路由守卫与登录后跳转', () => {
  it('未登录访问受保护页面 → 登录页；开发用户登录后回到原目标（保留查询串）并继续使用会话', async () => {
    const user = userEvent.setup();
    const backend = makeBackend(null);
    const harness = installFetch(backend.handler);

    renderApp(`/incidents/${INCIDENT_ID}?tab=report`);

    expect(await screen.findByRole('heading', { level: 1, name: '登录工作台' })).toBeInTheDocument();
    expect(screen.getByText(/使用你的工作身份进入事件中心/)).toBeInTheDocument();
    expect(screen.getAllByRole('button', { name: /身份登录/ })).toHaveLength(3);
    // 尚未登录时不会请求受保护的事件接口
    expect(harness.find('GET', `/incidents/${INCIDENT_ID}`)).toHaveLength(0);

    await user.click(screen.getByRole('button', { name: /值班开发（开发）（响应人）身份登录/ }));

    expect(
      await screen.findByRole('heading', { level: 1, name: 'payment-service 5xx 激增' }),
    ).toBeInTheDocument();
    // 目标路径是 next 中的 /incidents/inc-001，而不是列表页
    expect(harness.find('GET', `/incidents/${INCIDENT_ID}`)).toHaveLength(1);
    expect(harness.find('GET', `/incidents/${INCIDENT_ID}/timeline`)).toHaveLength(1);

    const loginCall = harness.last('POST', '/auth/dev/login');
    expect(loginCall?.body).toEqual({ user_id: 'dev-responder' });
    expect(loginCall?.headers['x-csrf-token']).toBeUndefined();

    // 登录后的事件/时间线为 Cookie 会话读请求；通知先探测一次（具有 notifications:read）
    await waitFor(() => expect(harness.find('GET', '/notifications').length).toBeGreaterThan(0));
    expect(screen.getByRole('button', { name: '退出登录' })).toBeInTheDocument();
  });

  it('恶意 next 被拒绝：登录后只回到站内事件中心', async () => {
    const user = userEvent.setup();
    const backend = makeBackend(null);
    const harness = installFetch(backend.handler);

    renderApp('/login?next=https%3A%2F%2Fevil.example%2Fincidents%3Fsteal%3D1');
    expect(await screen.findByRole('heading', { level: 1, name: '登录工作台' })).toBeInTheDocument();

    await user.click(screen.getByRole('button', { name: /值班开发（开发）（响应人）身份登录/ }));

    expect(await screen.findByRole('heading', { level: 1, name: '事件中心' })).toBeInTheDocument();
    expect(harness.find('GET', '/incidents')).toHaveLength(1);
    expect(harness.calls.every((call) => call.url.origin === 'http://localhost')).toBe(true);
    expect(harness.calls.some((call) => call.url.href.includes('evil.example'))).toBe(false);
  });

  it('next 为协议相对地址时同样回退到 /incidents', async () => {
    const user = userEvent.setup();
    const backend = makeBackend(null);
    const harness = installFetch(backend.handler);

    renderApp('/login?next=%2F%2Fevil.example%2Fphish');
    await screen.findByRole('heading', { level: 1, name: '登录工作台' });
    await user.click(screen.getByRole('button', { name: /值班开发（开发）（响应人）身份登录/ }));

    expect(await screen.findByRole('heading', { level: 1, name: '事件中心' })).toBeInTheDocument();
    expect(harness.find('GET', '/incidents')).toHaveLength(1);
    expect(harness.calls.some((call) => call.url.href.includes('evil.example'))).toBe(false);
  });

  it('已登录访问 /login 直接跳转到安全 next（/notifications）', async () => {
    const backend = makeBackend(makeSession('responder'));
    const harness = installFetch(backend.handler);

    renderApp('/login?next=%2Fnotifications');

    expect(await screen.findByRole('heading', { level: 1, name: '通知中心' })).toBeInTheDocument();
    await waitFor(() => expect(harness.find('GET', '/notifications').length).toBeGreaterThan(0));
    expect(harness.find('POST', '/auth/dev/login')).toHaveLength(0);
    expect(screen.queryByRole('heading', { name: '登录工作台' })).not.toBeInTheDocument();
  });

  it('已登录访问 /login 且 next 非法时回到事件中心', async () => {
    const backend = makeBackend(makeSession('viewer'));
    installFetch(backend.handler);

    renderApp('/login?next=https%3A%2F%2Fevil.example');
    expect(await screen.findByRole('heading', { level: 1, name: '事件中心' })).toBeInTheDocument();
  });
});

describe('会话失效（全局 401）', () => {
  it('受保护请求返回 401 → 跳转登录、保留 next、提示会话过期；重新登录后回到原筛选列表', async () => {
    const user = userEvent.setup();
    const backend = makeBackend(makeSession('responder'));
    backend.setListStatus(401);
    const harness = installFetch(backend.handler);

    renderApp('/incidents?status=report_ready');

    expect(await screen.findByRole('heading', { level: 1, name: '登录工作台' })).toBeInTheDocument();
    expect(
      screen.getByText('登录状态已失效或会话已过期，请重新登录后继续。'),
    ).toBeInTheDocument();
    expect(harness.find('GET', '/incidents')).toHaveLength(1);

    // 会话确实失效：重新登录后 list 恢复正常，并带着 next 中的筛选条件回到列表。
    backend.setListStatus(null);
    await user.click(screen.getByRole('button', { name: /值班开发（开发）（响应人）身份登录/ }));

    expect(await screen.findByRole('heading', { level: 1, name: '事件中心' })).toBeInTheDocument();
    await waitFor(() => expect(harness.find('GET', '/incidents').length).toBeGreaterThanOrEqual(2));
    expect(harness.last('GET', '/incidents')?.query.get('status')).toBe('report_ready');
  });
});

describe('退出登录', () => {
  it('退出登录发送带 CSRF 的 POST /auth/logout，成功后在登录页提示已安全退出', async () => {
    const user = userEvent.setup();
    const backend = makeBackend(makeSession('responder'));
    const harness = installFetch(backend.handler);

    renderApp('/incidents');
    expect(await screen.findByRole('heading', { level: 1, name: '事件中心' })).toBeInTheDocument();

    await user.click(screen.getByRole('button', { name: '退出登录' }));

    expect(await screen.findByRole('heading', { level: 1, name: '登录工作台' })).toBeInTheDocument();
    expect(screen.getByText('你已安全退出登录。')).toBeInTheDocument();
    const logoutCall = harness.last('POST', '/auth/logout');
    expect(logoutCall).toBeDefined();
    expect(logoutCall?.headers['x-csrf-token']).toBe('csrf-responder-token');
    expect(harness.find('POST', '/auth/logout')).toHaveLength(1);
  });

  it('退出失败时保留登录态并提示错误，可再次退出', async () => {
    const user = userEvent.setup();
    const backend = makeBackend(makeSession('responder'));
    backend.setLogoutFails(true);
    installFetch(backend.handler);

    renderApp('/incidents');
    await screen.findByRole('heading', { level: 1, name: '事件中心' });

    await user.click(screen.getByRole('button', { name: '退出登录' }));

    expect(await screen.findByText('退出登录失败')).toBeInTheDocument();
    expect(screen.getByText(/你仍处于登录状态/)).toBeInTheDocument();
    expect(screen.getByRole('heading', { level: 1, name: '事件中心' })).toBeInTheDocument();
    expect(screen.getByRole('button', { name: '退出登录' })).toBeEnabled();
    expect(screen.queryByRole('heading', { name: '登录工作台' })).not.toBeInTheDocument();

    backend.setLogoutFails(false);
    await user.click(screen.getByRole('button', { name: '退出登录' }));
    expect(await screen.findByRole('heading', { level: 1, name: '登录工作台' })).toBeInTheDocument();
  });
});

describe('兜底与认证故障', () => {
  it('未知路由展示 404 页面，可返回事件中心', async () => {
    const backend = makeBackend(null);
    installFetch(backend.handler);

    renderApp('/no-such-page');

    expect(await screen.findByRole('heading', { level: 1, name: '页面不存在' })).toBeInTheDocument();
    const backLink = screen.getByRole('link', { name: /返回事件中心/ });
    expect(backLink).toHaveAttribute('href', '/incidents');
    expect(screen.queryByRole('heading', { name: '登录工作台' })).not.toBeInTheDocument();
  });

  it('认证服务不可用：登录页展示“登录暂不可用”，重试成功后恢复登录方式', async () => {
    const user = userEvent.setup();
    let failing = true;
    const harness = installFetch((request) => {
      if (request.path === '/auth/config' || request.path === '/auth/session') {
        if (failing) return apiError(503, 'SERVICE_UNAVAILABLE', '认证服务暂不可用', 'req-auth-down');
        if (request.path === '/auth/config') return { body: DEV_AUTH_CONFIG };
        return apiError(401, 'AUTHENTICATION_REQUIRED', 'Authentication is required', 'req-auth');
      }
      return undefined;
    });

    renderApp('/login');

    expect(await screen.findByRole('heading', { level: 1, name: '登录暂不可用' })).toBeInTheDocument();
    expect(screen.getByText(/认证服务暂不可用/)).toBeInTheDocument();

    failing = false;
    await user.click(screen.getByRole('button', { name: /重试/ }));

    expect(await screen.findByRole('heading', { level: 1, name: '登录工作台' })).toBeInTheDocument();
    expect(screen.getAllByRole('button', { name: /身份登录/ })).toHaveLength(3);
    expect(harness.find('GET', '/auth/session').length).toBeGreaterThanOrEqual(2);
  });

  it('登录页没有可用登录方式时给出配置提示', async () => {
    const harness = installFetch((request) => {
      if (request.path === '/auth/config') {
        return { body: { mode: 'oidc', oidc_enabled: false, dev_users: [] } };
      }
      if (request.path === '/auth/session') {
        return apiError(401, 'AUTHENTICATION_REQUIRED', 'Authentication is required', 'req-auth');
      }
      return undefined;
    });

    renderApp('/login');
    expect(await screen.findByText('暂无可用的登录方式')).toBeInTheDocument();
    expect(screen.getByText(/当前服务未启用企业单点登录/)).toBeInTheDocument();
    expect(harness.find('GET', '/auth/config')).toHaveLength(1);
  });
});
