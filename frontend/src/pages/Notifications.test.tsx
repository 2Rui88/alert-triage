import { screen, waitFor, within } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import { describe, expect, it } from 'vitest';
import type { NotificationView, SessionView } from '../api/types';
import {
  apiError,
  DEV_AUTH_CONFIG,
  detailResponse,
  INCIDENT_ID,
  installFetch,
  makeIncidentDetail,
  makeNotifications,
  makeSession,
  makeTimeline,
  type ApiHandler,
  type RecordedRequest,
} from '../test/fakeApi';
import { renderApp } from '../test/renderApp';

interface NotificationBackend {
  handler: ApiHandler;
  state: {
    items: NotificationView[];
    listFails: boolean;
  };
}

/** 通知假后端：支持列表过滤（unread_only）、标记已读、失败注入与事件详情跳转。 */
function notificationsBackend(options: {
  items?: NotificationView[];
  session?: SessionView;
} = {}): NotificationBackend {
  const session = options.session ?? makeSession('responder');
  const state = {
    items: (options.items ?? makeNotifications()).map((item) => ({ ...item })),
    listFails: false,
  };

  const handler: ApiHandler = (request: RecordedRequest) => {
    if (request.method === 'GET' && request.path === '/auth/config') {
      return { body: DEV_AUTH_CONFIG };
    }
    if (request.method === 'GET' && request.path === '/auth/session') {
      return { body: session };
    }
    if (request.method === 'GET' && request.path === '/notifications') {
      if (state.listFails) {
        return apiError(500, 'INTERNAL_ERROR', '通知服务暂时不可用', 'req-ntf-500');
      }
      const unreadOnly = request.query.get('unread_only') === 'true';
      const visible = unreadOnly ? state.items.filter((item) => !item.read_at) : state.items;
      return {
        body: {
          items: visible.map((item) => ({ ...item })),
          unread_count: state.items.filter((item) => !item.read_at).length,
        },
      };
    }
    const readMatch = /^\/notifications\/([^/]+)\/read$/.exec(request.path);
    if (request.method === 'POST' && readMatch) {
      const target = state.items.find((item) => item.id === decodeURIComponent(readMatch[1] ?? ''));
      if (!target) return apiError(404, 'NOTIFICATION_NOT_FOUND', '通知不存在');
      if (!target.read_at) target.read_at = '2026-12-19T14:20:00Z';
      return { status: 204 };
    }
    if (request.method === 'GET' && request.path === `/incidents/${INCIDENT_ID}`) {
      return { body: detailResponse(makeIncidentDetail()) };
    }
    if (request.method === 'GET' && request.path === `/incidents/${INCIDENT_ID}/timeline`) {
      return { body: { items: makeTimeline() } };
    }
    return undefined;
  };

  return { handler, state };
}

describe('通知抽屉与面包屑未读数', () => {
  it('铃铛显示未读数；打开抽屉列出通知；单条标为已读发送带 CSRF 的 POST 并更新计数', async () => {
    const user = userEvent.setup();
    const backend = notificationsBackend();
    const harness = installFetch(backend.handler);

    renderApp('/notifications');
    await screen.findByRole('heading', { level: 1, name: '通知中心' });

    const bell = await screen.findByRole('button', { name: '打开通知，1 条未读' });
    expect(bell).toHaveAttribute('aria-haspopup', 'dialog');
    expect(bell).toHaveAttribute('aria-expanded', 'false');

    await user.click(bell);

    const dialog = await screen.findByRole('dialog');
    expect(bell).toHaveAttribute('aria-expanded', 'true');
    expect(within(dialog).getByRole('heading', { name: /通知/ })).toBeInTheDocument();
    expect(within(dialog).getByText('诊断报告已生成')).toBeInTheDocument();
    expect(within(dialog).getByText('调查证据不足')).toBeInTheDocument();
    expect(within(dialog).getAllByText('未读').length).toBeGreaterThan(0);

    // 抽屉只加载一次列表（limit=50）；ntf-001 未读，ntf-002 已读
    expect(harness.last('GET', '/notifications')?.query.get('limit')).toBe('50');
    const markButton = within(dialog).getByRole('button', { name: '标为已读' });
    await user.click(markButton);

    await waitFor(() =>
      expect(harness.find('POST', '/notifications/ntf-001/read')).toHaveLength(1),
    );
    const readCall = harness.last('POST', '/notifications/ntf-001/read');
    expect(readCall?.headers['x-csrf-token']).toBe('csrf-responder-token');
    expect(readCall?.rawBody).toBeUndefined();

    await waitFor(() => expect(within(dialog).getByText('全部已读')).toBeInTheDocument());
    expect(within(dialog).queryByRole('button', { name: '标为已读' })).not.toBeInTheDocument();
    expect(within(dialog).getAllByText('已读').length).toBeGreaterThan(0);
    expect(
      screen.getByRole('button', { name: '打开通知，暂无未读' }),
    ).toBeInTheDocument();

    // 关闭抽屉后焦点归还铃铛
    await user.click(within(dialog).getByRole('button', { name: '关闭通知' }));
    await waitFor(() => expect(screen.queryByRole('dialog')).not.toBeInTheDocument());
    expect(screen.getByRole('button', { name: '打开通知，暂无未读' })).toHaveFocus();
  });

  it('点击未读通知标题会标为已读、关闭抽屉并跳到对应事件详情', async () => {
    const user = userEvent.setup();
    const backend = notificationsBackend();
    const harness = installFetch(backend.handler);

    renderApp('/notifications');
    await screen.findByRole('heading', { level: 1, name: '通知中心' });

    await user.click(await screen.findByRole('button', { name: '打开通知，1 条未读' }));
    const dialog = await screen.findByRole('dialog');
    await user.click(within(dialog).getByRole('link', { name: /诊断报告已生成/ }));

    expect(
      await screen.findByRole('heading', { level: 1, name: 'payment-service 5xx 激增' }),
    ).toBeInTheDocument();
    await waitFor(() =>
      expect(harness.find('POST', '/notifications/ntf-001/read')).toHaveLength(1),
    );
    await waitFor(() => expect(screen.queryByRole('dialog')).not.toBeInTheDocument());
    expect(harness.find('GET', `/incidents/${INCIDENT_ID}`)).toHaveLength(1);
  });

  it('抽屉加载失败显示错误态，可重试；重试成功后展示通知', async () => {
    const user = userEvent.setup();
    const backend = notificationsBackend();
    backend.state.listFails = true;
    installFetch(backend.handler);

    renderApp('/notifications');
    await screen.findByRole('heading', { level: 1, name: '通知中心' });

    // 页面初始加载失败（后续由通知中心页展示错误态）
    expect(await screen.findByText('通知加载失败')).toBeInTheDocument();
    // 抽屉仍可打开，并展示同一错误
    await user.click(screen.getByRole('button', { name: '打开通知，暂无未读' }));
    const dialog = await screen.findByRole('dialog');
    expect(within(dialog).getByText('通知加载失败')).toBeInTheDocument();
    expect(within(dialog).getByText(/通知服务暂时不可用/)).toBeInTheDocument();

    backend.state.listFails = false;
    const retryButtons = within(dialog).getAllByRole('button', { name: '重试' });
    await user.click(retryButtons[0] as HTMLElement);

    expect(await within(dialog).findByText('诊断报告已生成')).toBeInTheDocument();
    await waitFor(() =>
      expect(within(dialog).queryByText('通知加载失败')).not.toBeInTheDocument(),
    );
  });
});

describe('通知中心页', () => {
  it('全部/未读筛选、未读计数与通知内容', async () => {
    const user = userEvent.setup();
    const backend = notificationsBackend();
    installFetch(backend.handler);

    renderApp('/notifications');
    await screen.findByRole('heading', { level: 1, name: '通知中心' });

    expect(await screen.findByText('诊断报告已生成')).toBeInTheDocument();
    expect(screen.getByText('调查证据不足')).toBeInTheDocument();
    expect(screen.getByText('INC-20261219-0001')).toBeInTheDocument();
    expect(screen.getAllByText('高度怀疑').length).toBeGreaterThan(0);

    const tabs = screen.getByRole('group', { name: '通知筛选' });
    const unreadTab = within(tabs).getByRole('button', { name: /未读/ });
    expect(unreadTab).toHaveTextContent('未读1');

    await user.click(unreadTab);
    await waitFor(() => expect(screen.queryByText('调查证据不足')).not.toBeInTheDocument());
    expect(screen.getByText('诊断报告已生成')).toBeInTheDocument();
    // 已读项被过滤后，其“标为已读”按钮也随之消失
    expect(screen.getAllByRole('button', { name: '标为已读' })).toHaveLength(1);

    await user.click(within(tabs).getByRole('button', { name: /全部通知/ }));
    expect(await screen.findByText('调查证据不足')).toBeInTheDocument();
    expect(screen.getByText('诊断报告已生成')).toBeInTheDocument();
  });

  it('全部已读：逐条 POST、刷新列表与计数，之后未读筛选展示空态', async () => {
    const user = userEvent.setup();
    const allUnread = makeNotifications().map((item) => ({ ...item, read_at: null }));
    const backend = notificationsBackend({ items: allUnread });
    const harness = installFetch(backend.handler);

    renderApp('/notifications');
    await screen.findByRole('heading', { level: 1, name: '通知中心' });
    expect(await screen.findByRole('button', { name: '打开通知，2 条未读' })).toBeInTheDocument();
    expect(screen.getAllByRole('button', { name: '标为已读' })).toHaveLength(2);

    await user.click(screen.getByRole('button', { name: '将全部未读通知标为已读' }));

    await waitFor(() =>
      expect(harness.find('POST', '/notifications/ntf-001/read')).toHaveLength(1),
    );
    await waitFor(() =>
      expect(harness.find('POST', '/notifications/ntf-002/read')).toHaveLength(1),
    );
    for (const id of ['ntf-001', 'ntf-002']) {
      const call = harness.last('POST', `/notifications/${id}/read`);
      expect(call?.headers['x-csrf-token']).toBe('csrf-responder-token');
    }
    // 全部已读前会先拉取 unread_only=true 的通知
    expect(
      harness
        .find('GET', '/notifications')
        .some((call) => call.query.get('unread_only') === 'true' && call.query.get('limit') === '100'),
    ).toBe(true);

    await waitFor(() =>
      expect(screen.queryByRole('button', { name: '将全部未读通知标为已读' })).not.toBeInTheDocument(),
    );
    expect(await screen.findByRole('button', { name: '打开通知，暂无未读' })).toBeInTheDocument();
    expect(screen.queryAllByRole('button', { name: '标为已读' })).toHaveLength(0);
    expect(screen.getAllByText('已读').length).toBeGreaterThanOrEqual(2);

    // 未读筛选为空时的空态
    const tabs = screen.getByRole('group', { name: '通知筛选' });
    await user.click(within(tabs).getByRole('button', { name: /未读/ }));
    expect(await screen.findByText('没有未读通知')).toBeInTheDocument();
    expect(screen.getByText(/所有通知都已读/)).toBeInTheDocument();
    await user.click(screen.getByRole('button', { name: '查看全部通知' }));
    expect(await screen.findByText('诊断报告已生成')).toBeInTheDocument();
  });

  it('暂无通知时展示空态与前往事件中心入口', async () => {
    const backend = notificationsBackend({ items: [] });
    installFetch(backend.handler);

    renderApp('/notifications');
    await screen.findByRole('heading', { level: 1, name: '通知中心' });

    expect(await screen.findByText('暂无通知')).toBeInTheDocument();
    expect(screen.getByText(/有新的报告发布或事件动态时/)).toBeInTheDocument();
    expect(screen.getByRole('link', { name: /前往事件中心/ })).toHaveAttribute('href', '/incidents');
    const refreshButtons = screen.getAllByRole('button', { name: /刷新通知/ });
    expect(refreshButtons.length).toBeGreaterThan(0);
    for (const button of refreshButtons) expect(button).toBeEnabled();
  });

  it('缺少 notifications:read 权限：隐藏铃铛与导航，直接访问展示无权查看', async () => {
    const limitedSession = makeSession('responder');
    limitedSession.user.permissions = ['incidents:read'];
    const backend = notificationsBackend({ session: limitedSession });
    const harness = installFetch(backend.handler);

    renderApp('/notifications');

    expect(await screen.findByRole('heading', { name: '无权查看通知' })).toBeInTheDocument();
    expect(screen.getByText(/当前账号没有查看站内通知所需的权限（notifications:read）/)).toBeInTheDocument();
    expect(screen.queryByRole('button', { name: /打开通知/ })).not.toBeInTheDocument();
    expect(screen.queryByRole('link', { name: /^通知/ })).not.toBeInTheDocument();
    // 无权限时不应请求通知接口
    expect(harness.find('GET', '/notifications')).toHaveLength(0);
    expect(screen.getByRole('link', { name: '返回事件中心' })).toHaveAttribute('href', '/incidents');
  });

  it('通知列表加载失败：错误态可重试；重试成功后展示通知', async () => {
    const user = userEvent.setup();
    const backend = notificationsBackend();
    backend.state.listFails = true;
    const harness = installFetch(backend.handler);

    renderApp('/notifications');
    await screen.findByRole('heading', { level: 1, name: '通知中心' });

    expect(await screen.findByText('通知加载失败')).toBeInTheDocument();
    expect(screen.getByText(/没有成功获取通知列表/)).toBeInTheDocument();
    expect(screen.getByText(/错误码 INTERNAL_ERROR · 请求 ID req-ntf-500/)).toBeInTheDocument();
    expect(screen.queryByText('诊断报告已生成')).not.toBeInTheDocument();

    backend.state.listFails = false;
    const retry = screen.getByRole('button', { name: '重试' });
    await user.click(retry);

    expect(await screen.findByText('诊断报告已生成')).toBeInTheDocument();
    expect(screen.queryByText('通知加载失败')).not.toBeInTheDocument();
    expect(harness.find('GET', '/notifications').length).toBeGreaterThanOrEqual(2);
  });
});
