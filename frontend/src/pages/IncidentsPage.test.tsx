import { screen, waitFor, within } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import { describe, expect, it } from 'vitest';
import type { IncidentSummary } from '../api/types';
import {
  apiError,
  DEV_AUTH_CONFIG,
  incidentSummary,
  installFetch,
  makeSession,
  type ApiHandler,
  type FakeResult,
  type RecordedRequest,
} from '../test/fakeApi';
import { renderApp } from '../test/renderApp';

const secondIncident: IncidentSummary = {
  ...incidentSummary,
  id: 'inc-002',
  incident_number: 'INC-20261219-0002',
  title: 'order-service 延迟升高',
  service: 'order-service',
  severity: 'high',
  status: 'investigating',
  latest_report_status: null,
  updated_at: '2026-12-19T14:07:00Z',
};

const thirdIncident: IncidentSummary = {
  ...incidentSummary,
  id: 'inc-003',
  incident_number: 'INC-20261219-0003',
  title: 'inventory-service 超时',
  service: 'inventory-service',
  severity: 'medium',
  status: 'evidence_insufficient',
  latest_report_status: 'insufficient_evidence',
  updated_at: '2026-12-19T14:06:00Z',
};

/** 带登录态的最小后端：auth + 通知空列表 + 可替换的 list 处理器。 */
function pageBackend(list: (request: RecordedRequest) => FakeResult | Promise<FakeResult>) {
  const handler: ApiHandler = (request) => {
    if (request.method === 'GET' && request.path === '/auth/config') {
      return { body: DEV_AUTH_CONFIG };
    }
    if (request.method === 'GET' && request.path === '/auth/session') {
      return { body: makeSession('responder') };
    }
    if (request.method === 'GET' && request.path === '/notifications') {
      return { body: { items: [], unread_count: 0 } };
    }
    if (request.method === 'GET' && request.path === '/incidents') {
      return list(request);
    }
    return undefined;
  };
  return handler;
}

describe('事件中心：列表与分页', () => {
  it('加载中显示骨架屏，完成后展示列表；游标加载更多后显示全部', async () => {
    const user = userEvent.setup();
    let release: ((result: FakeResult) => void) | undefined;
    let firstGate: Promise<FakeResult> | null = new Promise<FakeResult>((resolve) => {
      release = resolve;
    });

    const harness = installFetch(
      pageBackend(async (request) => {
        if (request.query.get('cursor') === 'cursor-2') {
          return { body: { items: [thirdIncident], next_cursor: null } };
        }
        if (firstGate) {
          const gate = firstGate;
          firstGate = null;
          return gate;
        }
        return { body: { items: [incidentSummary], next_cursor: null } };
      }),
    );

    renderApp('/incidents');

    expect(await screen.findByText('正在加载事件列表…')).toBeInTheDocument();
    expect(screen.getByRole('heading', { level: 1, name: '事件中心' })).toBeInTheDocument();

    release?.({ body: { items: [incidentSummary, secondIncident], next_cursor: 'cursor-2' } });

    expect(await screen.findByText('payment-service 5xx 激增')).toBeInTheDocument();
    expect(screen.getByText('order-service 延迟升高')).toBeInTheDocument();
    expect(screen.getByText('INC-20261219-0001')).toBeInTheDocument();
    expect(screen.getByText('已加载 2 条')).toBeInTheDocument();
    expect(screen.queryByText('inventory-service 超时')).not.toBeInTheDocument();

    const table = screen.getByRole('table');
    expect(within(table).getByRole('columnheader', { name: '事件' })).toBeInTheDocument();
    expect(within(table).getByRole('columnheader', { name: '状态' })).toBeInTheDocument();
    expect(screen.getByRole('link', { name: /payment-service 5xx 激增/ })).toHaveAttribute(
      'href',
      '/incidents/inc-001',
    );

    const firstRequest = harness.find('GET', '/incidents')[0];
    expect(firstRequest?.query.get('limit')).toBe('20');
    expect(firstRequest?.query.has('cursor')).toBe(false);

    await user.click(screen.getByRole('button', { name: /加载更多/ }));

    expect(await screen.findByText('inventory-service 超时')).toBeInTheDocument();
    expect(screen.getByText('已加载 3 条 · 已显示全部')).toBeInTheDocument();
    expect(screen.queryByRole('button', { name: /加载更多/ })).not.toBeInTheDocument();

    const secondRequest = harness.find('GET', '/incidents')[1];
    expect(secondRequest?.query.get('cursor')).toBe('cursor-2');
    expect(secondRequest?.query.get('limit')).toBe('20');
  });

  it('没有任何执行修复/审批/创建入口', async () => {
    installFetch(
      pageBackend(() => ({ body: { items: [incidentSummary, secondIncident], next_cursor: null } })),
    );
    renderApp('/incidents');
    await screen.findByText('payment-service 5xx 激增');

    const buttons = screen.getAllByRole('button');
    for (const button of buttons) {
      expect(button.textContent ?? '').not.toMatch(/执行|修复|批准|审批|同意|回滚|创建/);
    }
    const links = screen.getAllByRole('link');
    for (const link of links) {
      expect(link.textContent ?? '').not.toMatch(/执行|修复|批准|审批|创建/);
    }
  });
});

describe('事件中心：筛选与 URL 同步', () => {
  it('从 URL 恢复合法筛选（忽略非法枚举），提交筛选写入 URL 并传给 API，chip 可移除、可清除全部', async () => {
    const user = userEvent.setup();
    const harness = installFetch(
      pageBackend(() => ({ body: { items: [incidentSummary], next_cursor: null } })),
    );

    renderApp('/incidents?status=bogus&severity=critical&service=payment-service');

    expect(await screen.findByText('payment-service 5xx 激增')).toBeInTheDocument();

    // 首次请求：非法 status 被忽略，合法 severity/service 生效
    const firstRequest = harness.find('GET', '/incidents')[0];
    expect(firstRequest?.query.has('status')).toBe(false);
    expect(firstRequest?.query.get('severity')).toBe('critical');
    expect(firstRequest?.query.get('service')).toBe('payment-service');

    // 表单回填 URL 筛选
    expect(screen.getByLabelText('状态')).toHaveValue('');
    expect(screen.getByLabelText('严重级别')).toHaveValue('critical');
    expect(screen.getByLabelText('服务')).toHaveValue('payment-service');

    await user.selectOptions(screen.getByLabelText('状态'), 'report_ready');
    await user.selectOptions(screen.getByLabelText('环境'), 'production');
    await user.click(screen.getByRole('button', { name: '查询' }));

    await waitFor(() => expect(harness.find('GET', '/incidents')).toHaveLength(2));
    expect(await screen.findByText('payment-service 5xx 激增')).toBeInTheDocument();
    const secondRequest = harness.last('GET', '/incidents');
    expect(secondRequest?.query.get('status')).toBe('report_ready');
    expect(secondRequest?.query.get('severity')).toBe('critical');
    expect(secondRequest?.query.get('environment')).toBe('production');
    expect(secondRequest?.query.get('service')).toBe('payment-service');

    expect(await screen.findByRole('button', { name: '移除筛选条件：状态：报告就绪' })).toBeInTheDocument();
    expect(screen.getByRole('button', { name: '移除筛选条件：严重级别：严重（critical）' })).toBeInTheDocument();
    expect(screen.getByRole('button', { name: '移除筛选条件：环境：生产（production）' })).toBeInTheDocument();
    expect(screen.getByRole('button', { name: '移除筛选条件：服务：payment-service' })).toBeInTheDocument();
    expect(screen.getByText('当前筛选')).toBeInTheDocument();

    // 移除单个 chip → URL 与请求同步更新，其它条件保留
    await user.click(screen.getByRole('button', { name: '移除筛选条件：状态：报告就绪' }));
    await waitFor(() => expect(harness.find('GET', '/incidents')).toHaveLength(3));
    expect(await screen.findByText('payment-service 5xx 激增')).toBeInTheDocument();
    const thirdRequest = harness.last('GET', '/incidents');
    expect(thirdRequest?.query.has('status')).toBe(false);
    expect(thirdRequest?.query.get('severity')).toBe('critical');
    expect(thirdRequest?.query.get('environment')).toBe('production');
    expect(thirdRequest?.query.get('service')).toBe('payment-service');
    await waitFor(() =>
      expect(
        screen.queryByRole('button', { name: '移除筛选条件：状态：报告就绪' }),
      ).not.toBeInTheDocument(),
    );

    // 清除全部 → 只保留分页参数
    await waitFor(() => expect(screen.getByRole('button', { name: '清除全部' })).toBeEnabled());
    await user.click(screen.getByRole('button', { name: '清除全部' }));
    await waitFor(() => expect(harness.find('GET', '/incidents')).toHaveLength(4));
    expect(await screen.findByText('payment-service 5xx 激增')).toBeInTheDocument();
    const fourthRequest = harness.last('GET', '/incidents');
    expect(fourthRequest?.query.get('limit')).toBe('20');
    expect(fourthRequest?.query.has('status')).toBe(false);
    expect(fourthRequest?.query.has('severity')).toBe(false);
    expect(fourthRequest?.query.has('environment')).toBe(false);
    expect(fourthRequest?.query.has('service')).toBe(false);
    await waitFor(() => expect(screen.queryByText('当前筛选')).not.toBeInTheDocument());
    expect(screen.getByLabelText('严重级别')).toHaveValue('');
  });
});

describe('事件中心：空态、错误与权限', () => {
  it('无事件与筛选无结果分别展示对应空态，并可刷新/清除筛选', async () => {
    const user = userEvent.setup();
    const harness = installFetch(
      pageBackend(() => ({ body: { items: [], next_cursor: null } })),
    );

    const first = renderApp('/incidents');
    expect(await screen.findByText('还没有事件')).toBeInTheDocument();
    expect(screen.getByText(/当告警通过 Webhook 接入/)).toBeInTheDocument();
    await user.click(screen.getByRole('button', { name: /刷新列表/ }));
    await waitFor(() => expect(harness.find('GET', '/incidents')).toHaveLength(2));
    first.unmount();

    renderApp('/incidents?status=failed');
    expect(await screen.findByText('没有符合条件的事件')).toBeInTheDocument();
    expect(screen.getByText(/当前筛选条件下没有匹配的事件/)).toBeInTheDocument();

    const before = harness.find('GET', '/incidents').length;
    await user.click(screen.getByRole('button', { name: '清除筛选' }));
    await waitFor(() => expect(harness.find('GET', '/incidents').length).toBe(before + 1));
    expect(harness.last('GET', '/incidents')?.query.has('status')).toBe(false);
    expect(await screen.findByText('还没有事件')).toBeInTheDocument();
  });

  it('403 展示无权访问面板与错误码，重新加载成功后展示列表', async () => {
    const user = userEvent.setup();
    let forbidden = true;
    installFetch(
      pageBackend(() =>
        forbidden
          ? apiError(403, 'FORBIDDEN', '缺少 incidents:read 权限', 'req-403-list')
          : { body: { items: [incidentSummary], next_cursor: null } },
      ),
    );

    renderApp('/incidents');

    expect(await screen.findByRole('heading', { name: '无权查看事件列表' })).toBeInTheDocument();
    expect(screen.getByText(/当前账号没有查看事件列表所需的权限（incidents:read）/)).toBeInTheDocument();
    expect(screen.getByText(/错误码 FORBIDDEN · 请求 ID req-403-list/)).toBeInTheDocument();
    expect(screen.queryByText('payment-service 5xx 激增')).not.toBeInTheDocument();
    // 403 时无障碍地给出可重试入口，而不是仅显示空白
    expect(screen.getByRole('button', { name: /重新加载/ })).toBeEnabled();

    forbidden = false;
    await user.click(screen.getByRole('button', { name: /重新加载/ }));

    expect(await screen.findByText('payment-service 5xx 激增')).toBeInTheDocument();
    expect(screen.queryByRole('heading', { name: '无权查看事件列表' })).not.toBeInTheDocument();
  });

  it('加载失败展示错误码并支持重试成功', async () => {
    const user = userEvent.setup();
    let failing = true;
    installFetch(
      pageBackend(() =>
        failing
          ? apiError(500, 'INTERNAL_ERROR', '服务暂时不可用', 'req-500-list')
          : { body: { items: [incidentSummary], next_cursor: null } },
      ),
    );

    renderApp('/incidents');

    expect(await screen.findByText('事件列表加载失败')).toBeInTheDocument();
    expect(screen.getByText(/错误码 INTERNAL_ERROR · 请求 ID req-500-list/)).toBeInTheDocument();
    expect(screen.getByText('服务暂时不可用')).toBeInTheDocument();
    expect(screen.queryByText('payment-service 5xx 激增')).not.toBeInTheDocument();

    failing = false;
    await user.click(screen.getByRole('button', { name: '重试' }));

    expect(await screen.findByText('payment-service 5xx 激增')).toBeInTheDocument();
    expect(screen.queryByText('事件列表加载失败')).not.toBeInTheDocument();
  });

  it('加载更多失败保留已有列表并可就地重试；刷新失败保留旧数据并提示', async () => {
    const user = userEvent.setup();
    let mode: 'initial' | 'more-fail' | 'more-ok' | 'refresh-fail' | 'refresh-ok' = 'initial';
    const harness = installFetch(
      pageBackend((request) => {
        if (request.query.get('cursor') === 'cursor-2') {
          return mode === 'more-fail'
            ? apiError(500, 'INTERNAL_ERROR', '分页服务暂时不可用', 'req-more')
            : { body: { items: [thirdIncident], next_cursor: null } };
        }
        if (mode === 'refresh-fail') {
          return apiError(500, 'INTERNAL_ERROR', '刷新服务暂时不可用', 'req-refresh');
        }
        return { body: { items: [incidentSummary, secondIncident], next_cursor: 'cursor-2' } };
      }),
    );

    renderApp('/incidents');
    await screen.findByText('payment-service 5xx 激增');

    // 加载更多失败：已加载事件仍在，出现错误提示与重试
    mode = 'more-fail';
    await user.click(screen.getByRole('button', { name: /加载更多/ }));
    expect(await screen.findByText('加载更多失败')).toBeInTheDocument();
    expect(screen.getByText(/已加载的事件仍可查看/)).toBeInTheDocument();
    expect(screen.getByText(/错误码 INTERNAL_ERROR · 请求 ID req-more/)).toBeInTheDocument();
    expect(screen.getByText('payment-service 5xx 激增')).toBeInTheDocument();
    expect(screen.getByText('order-service 延迟升高')).toBeInTheDocument();

    mode = 'more-ok';
    await user.click(screen.getByRole('button', { name: '重试' }));
    expect(await screen.findByText('inventory-service 超时')).toBeInTheDocument();
    expect(screen.queryByText('加载更多失败')).not.toBeInTheDocument();
    expect(screen.getByText('已加载 3 条 · 已显示全部')).toBeInTheDocument();

    // 刷新失败：保留旧数据并提示可重试
    mode = 'refresh-fail';
    await user.click(screen.getByRole('button', { name: '刷新事件列表' }));
    expect(await screen.findByText('刷新事件列表失败')).toBeInTheDocument();
    expect(screen.getByText(/当前显示的是上次成功加载的事件列表/)).toBeInTheDocument();
    expect(screen.getByText('inventory-service 超时')).toBeInTheDocument();
    expect(screen.getByText('payment-service 5xx 激增')).toBeInTheDocument();

    mode = 'refresh-ok';
    const callsBefore = harness.find('GET', '/incidents').length;
    await user.click(screen.getByRole('button', { name: '重试' }));
    await waitFor(() => expect(harness.find('GET', '/incidents').length).toBe(callsBefore + 1));
    await waitFor(() => expect(screen.queryByText('刷新事件列表失败')).not.toBeInTheDocument());
    expect(screen.queryByText('inventory-service 超时')).not.toBeInTheDocument();
    expect(screen.getByText('已加载 2 条')).toBeInTheDocument();
  });
});
