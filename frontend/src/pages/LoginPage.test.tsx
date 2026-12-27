import { screen } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import { beforeEach, describe, expect, it, vi } from 'vitest';
import * as navigation from '../lib/navigation';
import {
  apiError,
  DEV_AUTH_CONFIG,
  installFetch,
  OIDC_AUTH_CONFIG,
} from '../test/fakeApi';
import { renderApp } from '../test/renderApp';

vi.mock('../lib/navigation', async (importOriginal) => {
  const actual = await importOriginal<typeof import('../lib/navigation')>();
  return { ...actual, startOidcLogin: vi.fn() };
});

function unauthHandler(config = DEV_AUTH_CONFIG) {
  return (request: { method: string; path: string }) => {
    if (request.method === 'GET' && request.path === '/auth/config') return { body: config };
    if (request.method === 'GET' && request.path === '/auth/session') {
      return apiError(401, 'AUTHENTICATION_REQUIRED', 'Authentication is required', 'req-auth');
    }
    return undefined;
  };
}

beforeEach(() => {
  vi.mocked(navigation.startOidcLogin).mockClear();
});

describe('登录页：OIDC 单点登录', () => {
  it('OIDC 模式下显示企业账号登录按钮，并把白名单内的 next 传给 OIDC 登录入口', async () => {
    const user = userEvent.setup();
    installFetch(unauthHandler(OIDC_AUTH_CONFIG));

    renderApp('/login?next=%2Fincidents%2Finc-001%3Ftab%3Dreport');

    expect(await screen.findByRole('heading', { level: 1, name: '登录工作台' })).toBeInTheDocument();
    expect(screen.getByRole('heading', { level: 2, name: '企业单点登录' })).toBeInTheDocument();
    expect(screen.queryByText('选择开发账号登录')).not.toBeInTheDocument();
    expect(screen.queryByRole('button', { name: /身份登录/ })).not.toBeInTheDocument();

    await user.click(screen.getByRole('button', { name: /使用企业账号登录（SSO）/ }));

    expect(navigation.startOidcLogin).toHaveBeenCalledTimes(1);
    expect(navigation.startOidcLogin).toHaveBeenCalledWith('/incidents/inc-001?tab=report');
    // 未直接 navigate 到站外
    expect(screen.getByRole('heading', { level: 1, name: '登录工作台' })).toBeInTheDocument();
  });

  it('OIDC 登录前对恶意 next 做白名单折叠，只传站内默认路径', async () => {
    const user = userEvent.setup();
    installFetch(unauthHandler(OIDC_AUTH_CONFIG));

    renderApp('/login?next=https%3A%2F%2Fevil.example%2Fphish%3Fnext%3D%2Fincidents');
    await screen.findByRole('heading', { level: 1, name: '登录工作台' });

    await user.click(screen.getByRole('button', { name: /使用企业账号登录（SSO）/ }));

    expect(navigation.startOidcLogin).toHaveBeenCalledWith('/incidents');
    expect(navigation.startOidcLogin).not.toHaveBeenCalledWith(expect.stringContaining('evil'));
  });

  it('同时启用 OIDC 与开发账号时提供两种登录方式（仅非生产）', async () => {
    installFetch(
      unauthHandler({
        mode: 'oidc',
        oidc_enabled: true,
        dev_users: DEV_AUTH_CONFIG.dev_users,
      }),
    );
    renderApp('/login');
    expect(await screen.findByRole('heading', { level: 1, name: '登录工作台' })).toBeInTheDocument();
    expect(screen.getByRole('button', { name: /使用企业账号登录（SSO）/ })).toBeInTheDocument();
    expect(screen.getByText('开发环境账号')).toBeInTheDocument();
    expect(screen.getByRole('button', { name: /只读观察者（开发）（只读成员）身份登录/ })).toBeInTheDocument();
  });
});

describe('登录页：开发用户登录', () => {
  it('开发登录被服务端拒绝（403）时提示当前环境不允许，并恢复可点击状态', async () => {
    const user = userEvent.setup();
    installFetch((request) => {
      if (request.method === 'POST' && request.path === '/auth/dev/login') {
        return apiError(403, 'FEATURE_DISABLED', '开发登录在非生产环境才可用');
      }
      return unauthHandler()(request);
    });

    renderApp('/login');
    await screen.findByRole('heading', { level: 1, name: '登录工作台' });

    const button = screen.getByRole('button', { name: /值班开发（开发）（响应人）身份登录/ });
    await user.click(button);

    expect(await screen.findByText('登录失败')).toBeInTheDocument();
    expect(screen.getByText('当前环境不允许使用开发账号登录。')).toBeInTheDocument();
    expect(screen.getByRole('heading', { level: 1, name: '登录工作台' })).toBeInTheDocument();
    expect(button).toBeEnabled();
  });

  it('登录响应缺少 user 时按异常响应处理，不进入工作台', async () => {
    const user = userEvent.setup();
    installFetch((request) => {
      if (request.method === 'POST' && request.path === '/auth/dev/login') {
        return { body: { csrf_token: 'x', expires_at: '2099-01-01T00:00:00Z' } };
      }
      return unauthHandler()(request);
    });

    renderApp('/login');
    await screen.findByRole('heading', { level: 1, name: '登录工作台' });

    await user.click(screen.getByRole('button', { name: /值班开发（开发）（响应人）身份登录/ }));

    expect(await screen.findByText('登录失败')).toBeInTheDocument();
    expect(screen.getByText('登录响应异常，请稍后重试。')).toBeInTheDocument();
    expect(screen.getByRole('heading', { level: 1, name: '登录工作台' })).toBeInTheDocument();
  });

  it('无可用登录方式时只展示配置提示，不渲染开发用户列表', async () => {
    installFetch(unauthHandler({ mode: 'oidc', oidc_enabled: false, dev_users: [] }));

    renderApp('/login');
    expect(await screen.findByText('暂无可用的登录方式')).toBeInTheDocument();
    expect(screen.queryByRole('button', { name: /身份登录/ })).not.toBeInTheDocument();
    expect(screen.queryByRole('button', { name: /使用企业账号登录/ })).not.toBeInTheDocument();
    expect(screen.getByRole('button', { name: '重新检查' })).toBeInTheDocument();
  });
});
