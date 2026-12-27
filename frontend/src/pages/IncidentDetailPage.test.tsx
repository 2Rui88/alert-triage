import { act, screen, waitFor, within } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import { describe, expect, it, vi } from 'vitest';
import type { SessionView } from '../api/types';
import {
  apiError,
  DEV_AUTH_CONFIG,
  detailResponse,
  INCIDENT_ID,
  installFetch,
  makeEvidenceDetail,
  makeIncidentDetail,
  makeReport,
  makeRun,
  makeSession,
  makeTimeline,
  type ApiHandler,
  type FakeResult,
  type RecordedRequest,
} from '../test/fakeApi';
import { renderApp } from '../test/renderApp';

const DETAIL_PATH = `/incidents/${INCIDENT_ID}`;
const TIMELINE_PATH = `${DETAIL_PATH}/timeline`;

type RouteMap = Record<string, (request: RecordedRequest) => FakeResult | Promise<FakeResult>>;

/** 详情页假后端：auth + 通知空列表 + 按 “METHOD path” 分发的路由表。 */
function detailBackend(role: 'viewer' | 'responder' | 'admin', routes: RouteMap): ApiHandler {
  const session: SessionView = makeSession(role);
  return (request) => {
    if (request.method === 'GET' && request.path === '/auth/config') {
      return { body: DEV_AUTH_CONFIG };
    }
    if (request.method === 'GET' && request.path === '/auth/session') {
      return { body: session };
    }
    if (request.method === 'GET' && request.path === '/notifications') {
      return { body: { items: [], unread_count: 0 } };
    }
    const handler = routes[`${request.method} ${request.path}`];
    return handler ? handler(request) : undefined;
  };
}

function fullReportRoutes(
  extra: RouteMap = {},
): RouteMap {
  return {
    [`GET ${DETAIL_PATH}`]: () => ({ body: detailResponse(makeIncidentDetail()) }),
    [`GET ${TIMELINE_PATH}`]: () => ({ body: { items: makeTimeline() } }),
    [`GET ${DETAIL_PATH}/evidence/ev-001`]: () => ({ body: makeEvidenceDetail('ev-001') }),
    [`GET ${DETAIL_PATH}/evidence/ev-002`]: () => ({ body: makeEvidenceDetail('ev-002') }),
    ...extra,
  };
}

function expectNoDangerousActions() {
  const interactive = [...screen.getAllByRole('button'), ...screen.getAllByRole('link')];
  for (const element of interactive) {
    const label = `${element.textContent ?? ''} ${element.getAttribute('aria-label') ?? ''}`;
    expect(label).not.toMatch(/执行修复|立即修复|执行变更|批准|审批通过|同意变更|回滚|一键修复|执行处置/);
  }
}

describe('事件详情：完整报告视图', () => {
  it('展示事件头部、报告、分诊、当前调查、时间线，并可按权限追问/反馈', async () => {
    const user = userEvent.setup();
    const harness = installFetch(detailBackend('responder', fullReportRoutes()));

    renderApp(DETAIL_PATH);

    expect(
      await screen.findByRole('heading', { level: 1, name: 'payment-service 5xx 激增' }),
    ).toBeInTheDocument();
    await waitFor(() => expect(document.title).toContain('payment-service 5xx 激增'));
    expect(screen.getByText('INC-20261219-0001')).toBeInTheDocument();
    expect(screen.getByText(/生产环境 payment-service 在 14:02 起 5xx 比例骤增/)).toBeInTheDocument();
    expect(screen.getByText('prometheus')).toBeInTheDocument();
    expect(screen.getByText('3 条')).toBeInTheDocument();
    expect(screen.getByText('生产（production）')).toBeInTheDocument();
    expect(screen.getAllByText('严重').length).toBeGreaterThan(0);

    // 报告
    expect(screen.getByRole('heading', { name: '诊断报告' })).toBeInTheDocument();
    expect(screen.getByText(/现有证据指向数据库连接池耗尽/)).toBeInTheDocument();
    expect(screen.getByText(/高度怀疑数据库连接池耗尽导致请求超时/)).toBeInTheDocument();

    // 分诊摘要
    expect(screen.getByRole('heading', { name: '分诊摘要' })).toBeInTheDocument();
    expect(screen.getByText('故障排查')).toBeInTheDocument();
    expect(screen.getByText('C2 · 单领域有界调查')).toBeInTheDocument();
    expect(screen.getByText('R1 · 中风险')).toBeInTheDocument();
    expect(screen.getByText('db_connection_pool')).toBeInTheDocument();
    expect(screen.getByText('86%')).toBeInTheDocument();
    expect(screen.getByText('rule-db-pool')).toBeInTheDocument();
    expect(screen.getByText('告警涉及数据库连接超时')).toBeInTheDocument();

    // 当前调查
    expect(screen.getByRole('heading', { name: '当前调查' })).toBeInTheDocument();
    expect(screen.getByText('初始调查')).toBeInTheDocument();
    expect(screen.getByText('handlers.c2')).toBeInTheDocument();
    expect(screen.getByText('已完成')).toBeInTheDocument();
    expect(screen.getByText('请排查 payment-service 5xx 激增的原因')).toBeInTheDocument();
    expect(screen.getByText(/工具调用 5 次 · 模型调用 3 次/)).toBeInTheDocument();
    expect(screen.getByText('trace-001')).toBeInTheDocument();

    // 时间线：最新在前
    const timelineSection = screen
      .getByRole('heading', { name: /调查时间线/ })
      .closest('section') as HTMLElement;
    const timelineTitles = within(timelineSection)
      .getAllByRole('heading', { level: 3 })
      .map((heading) => heading.textContent);
    expect(timelineTitles).toEqual(['诊断报告已发布', '已检索日志证据', '事件已创建']);
    expect(within(timelineSection).getByText(/logs\.search 返回 2 条匹配/)).toBeInTheDocument();

    // 具备 ask/feedback 权限：两个表单均渲染；不是只读视图
    expect(screen.getByRole('heading', { name: '继续追问' })).toBeInTheDocument();
    expect(screen.getByRole('button', { name: /提交追问/ })).toBeEnabled();
    expect(screen.getByRole('heading', { name: '报告反馈' })).toBeInTheDocument();
    expect(screen.getByRole('button', { name: /提交反馈/ })).toBeEnabled();
    expect(screen.queryByRole('heading', { name: '只读视图' })).not.toBeInTheDocument();

    // 证据抽屉：点击报告中的证据引用 → 请求证据详情 → 展示内容 → Esc 关闭
    await user.click(screen.getByRole('button', { name: /查看证据详情：logs\.search（ev-001）/ }));
    const dialog = await screen.findByRole('dialog', { name: 'logs.search' });
    expect(await within(dialog).findByText(/Connection is not available/)).toBeInTheDocument();
    expect(within(dialog).getByText(/仅以纯文本展示/)).toBeInTheDocument();
    expect(harness.find('GET', `${DETAIL_PATH}/evidence/ev-001`)).toHaveLength(1);
    await user.keyboard('{Escape}');
    await waitFor(() => expect(screen.queryByRole('dialog')).not.toBeInTheDocument());

    // 时间线里的证据 chip 同样能打开抽屉（ev-001）
    await user.click(screen.getByRole('button', { name: '查看证据（ev-001）' }));
    expect(await screen.findByRole('dialog', { name: 'logs.search' })).toBeInTheDocument();
    await user.keyboard('{Escape}');

    expectNoDangerousActions();
  });

  it('viewer 只读：不渲染追问/反馈入口，展示只读说明，但仍可查看证据', async () => {
    const user = userEvent.setup();
    installFetch(detailBackend('viewer', fullReportRoutes()));

    renderApp(DETAIL_PATH);
    await screen.findByRole('heading', { level: 1, name: 'payment-service 5xx 激增' });

    expect(screen.getByRole('heading', { name: '诊断报告' })).toBeInTheDocument();
    expect(screen.queryByRole('heading', { name: '继续追问' })).not.toBeInTheDocument();
    expect(screen.queryByRole('button', { name: /提交追问/ })).not.toBeInTheDocument();
    expect(screen.queryByRole('heading', { name: '报告反馈' })).not.toBeInTheDocument();
    expect(screen.queryByRole('button', { name: /提交反馈/ })).not.toBeInTheDocument();
    expect(screen.queryByLabelText('追问内容')).not.toBeInTheDocument();
    expect(screen.queryByLabelText('补充说明（可选）')).not.toBeInTheDocument();

    expect(screen.getByRole('heading', { name: '只读视图' })).toBeInTheDocument();
    expect(screen.getByText(/当前账号仅具备查看权限，不能发起追问或提交反馈/)).toBeInTheDocument();

    // 只读用户仍可打开证据抽屉
    await user.click(screen.getByRole('button', { name: /查看证据详情：logs\.search（ev-001）/ }));
    expect(await screen.findByRole('dialog', { name: 'logs.search' })).toBeInTheDocument();
    expect(await screen.findByText(/Connection is not available/)).toBeInTheDocument();
    expectNoDangerousActions();
  });
});

describe('事件详情：调查中轮询与无报告状态', () => {
  it('调查进行中每 3 秒静默轮询，报告到达后自动替换状态面板', async () => {
    vi.useFakeTimers({ shouldAdvanceTime: true });
    let detailCalls = 0;
    const runningDetail = makeIncidentDetail({
      status: 'investigating',
      latest_run: makeRun({
        status: 'running',
        started_at: '2026-12-19T14:01:12Z',
        finished_at: null,
        stop_reason: null,
      }),
      report: null,
      latest_report_status: null,
    });

    installFetch(
      detailBackend('responder', {
        [`GET ${DETAIL_PATH}`]: () => {
          detailCalls += 1;
          if (detailCalls === 1) return { body: detailResponse(runningDetail) };
          return {
            body: detailResponse(
              makeIncidentDetail({
                status: 'report_ready',
                latest_run: makeRun({ status: 'completed' }),
                report: makeReport({
                  id: 'rep-polled',
                  conclusion: '轮询后到达的报告结论：连接池耗尽。',
                }),
                latest_report_status: 'highly_suspected',
              }),
            ),
          };
        },
        [`GET ${TIMELINE_PATH}`]: () => ({ body: { items: makeTimeline() } }),
      }),
    );

    renderApp(DETAIL_PATH);

    expect(await screen.findByText('调查正在进行，报告尚未生成')).toBeInTheDocument();
    expect(screen.getAllByText(/每 3 秒自动刷新/).length).toBeGreaterThan(0);
    expect(screen.queryByRole('heading', { name: '诊断报告' })).not.toBeInTheDocument();
    expect(detailCalls).toBe(1);

    await act(async () => {
      await vi.advanceTimersByTimeAsync(3100);
    });

    expect(await screen.findByRole('heading', { name: '诊断报告' })).toBeInTheDocument();
    expect(await screen.findByText('轮询后到达的报告结论：连接池耗尽。')).toBeInTheDocument();
    expect(screen.queryByText('调查正在进行，报告尚未生成')).not.toBeInTheDocument();
    expect(screen.queryByText(/每 3 秒自动刷新/)).not.toBeInTheDocument();
    expect(detailCalls).toBeGreaterThanOrEqual(2);
  });

  it('排队中/无报告时展示调查状态与空时间线，且仍允许追问', async () => {
    installFetch(
      detailBackend('responder', {
        [`GET ${DETAIL_PATH}`]: () => ({
          body: detailResponse(
            makeIncidentDetail({
              status: 'open',
              latest_run: makeRun({
                status: 'queued',
                started_at: null,
                finished_at: null,
                stop_reason: null,
                triage: null,
              }),
              report: null,
              latest_report_status: null,
            }),
          ),
        }),
        [`GET ${TIMELINE_PATH}`]: () => ({ body: { items: [] } }),
      }),
    );

    renderApp(DETAIL_PATH);

    expect(await screen.findByText('调查已排队，即将开始')).toBeInTheDocument();
    expect(screen.getByText('排队中')).toBeInTheDocument();
    expect(await screen.findByText('暂无时间线记录')).toBeInTheDocument();
    expect(screen.getByText(/当前尚无分诊结果/)).toBeInTheDocument();
    expect(screen.queryByRole('heading', { name: '诊断报告' })).not.toBeInTheDocument();
    expect(screen.queryByRole('heading', { name: '报告反馈' })).not.toBeInTheDocument();
    expect(screen.getByRole('heading', { name: '继续追问' })).toBeInTheDocument();
    expect(screen.queryByRole('heading', { name: '只读视图' })).not.toBeInTheDocument();
    expectNoDangerousActions();
  });

  it('时间线加载失败不影响报告展示，可单独重试时间线', async () => {
    const user = userEvent.setup();
    let timelineFails = true;
    installFetch(
      detailBackend('responder', fullReportRoutes({
        [`GET ${TIMELINE_PATH}`]: () =>
          timelineFails
            ? apiError(500, 'INTERNAL_ERROR', '时间线服务暂时不可用', 'req-timeline')
            : { body: { items: makeTimeline() } },
      })),
    );

    renderApp(DETAIL_PATH);
    expect(await screen.findByRole('heading', { name: '诊断报告' })).toBeInTheDocument();
    expect(await screen.findByText('时间线加载失败')).toBeInTheDocument();
    expect(screen.getByText(/时间线服务暂时不可用/)).toBeInTheDocument();
    expect(screen.getByText(/没有获取到调查时间线/)).toBeInTheDocument();
    expect(screen.getByRole('heading', { name: '诊断报告' })).toBeInTheDocument();

    timelineFails = false;
    await user.click(screen.getByRole('button', { name: '重试' }));

    expect(await screen.findByText('已检索日志证据')).toBeInTheDocument();
    expect(screen.queryByText('时间线加载失败')).not.toBeInTheDocument();
    expect(screen.getByRole('heading', { name: '诊断报告' })).toBeInTheDocument();
  });
});

describe('事件详情：追问与反馈', () => {
  it('追问提交：带 CSRF 与 Idempotency-Key，202 后静默刷新并进入新一轮调查状态', async () => {
    const user = userEvent.setup();
    let phase: 'initial' | 'follow_up' = 'initial';
    let detailCalls = 0;

    const harness = installFetch(
      detailBackend('responder', {
        [`GET ${DETAIL_PATH}`]: () => {
          detailCalls += 1;
          if (phase === 'initial') return { body: detailResponse(makeIncidentDetail()) };
          return {
            body: detailResponse(
              makeIncidentDetail({
                status: 'investigating',
                latest_run: makeRun({
                  id: 'run-002',
                  kind: 'follow_up',
                  status: 'running',
                  request_text: '请核对连接池等待队列与连接释放日志',
                  finished_at: null,
                  stop_reason: null,
                  triage: null,
                }),
                report: null,
                latest_run_id: 'run-002',
                latest_report_status: null,
              }),
            ),
          };
        },
        [`GET ${TIMELINE_PATH}`]: () => ({ body: { items: makeTimeline() } }),
        [`POST ${DETAIL_PATH}/questions`]: () => {
          phase = 'follow_up';
          return { status: 202, body: { run_id: 'run-002', status: 'queued', duplicate: false } };
        },
      }),
    );

    renderApp(DETAIL_PATH);
    await screen.findByRole('heading', { level: 1, name: 'payment-service 5xx 激增' });

    await user.type(screen.getByLabelText('追问内容'), '请核对连接池等待队列与连接释放日志');
    await user.click(screen.getByRole('button', { name: /提交追问/ }));

    expect(await screen.findByText('追问已提交')).toBeInTheDocument();
    expect(screen.getAllByText('run-002').length).toBeGreaterThan(0);

    // 202 接受后立即静默刷新，进入新一轮“调查中”状态
    expect(await screen.findByText('调查正在进行，报告尚未生成')).toBeInTheDocument();
    expect(screen.getByText('追问调查')).toBeInTheDocument();
    expect(detailCalls).toBeGreaterThanOrEqual(2);

    const questionCall = harness.last('POST', `${DETAIL_PATH}/questions`);
    expect(questionCall?.body).toEqual({ question: '请核对连接池等待队列与连接释放日志' });
    expect(questionCall?.headers['x-csrf-token']).toBe('csrf-responder-token');
    expect(questionCall?.headers['idempotency-key']).toBeTruthy();
    expect(questionCall?.headers['idempotency-key']?.length).toBeGreaterThanOrEqual(8);
    // 表单已清空，仍可继续追问
    expect(screen.getByLabelText('追问内容')).toHaveValue('');
    expectNoDangerousActions();
  });

  it('反馈提交：携带 report_id、判断与评论，成功后展示反馈编号', async () => {
    const user = userEvent.setup();
    const harness = installFetch(
      detailBackend('responder', fullReportRoutes({
        [`POST ${DETAIL_PATH}/feedback`]: () => ({ status: 201, body: { id: 'fb-001' } }),
      })),
    );

    renderApp(DETAIL_PATH);
    await screen.findByRole('heading', { name: '报告反馈' });

    await user.click(screen.getByRole('radio', { name: '正确' }));
    await user.click(screen.getByRole('radio', { name: '有帮助' }));
    await user.type(screen.getByLabelText('补充说明（可选）'), '希望补充连接池监控指标');
    await user.click(screen.getByRole('button', { name: /提交反馈/ }));

    expect(await screen.findByText('反馈已提交')).toBeInTheDocument();
    expect(screen.getByText('fb-001')).toBeInTheDocument();

    const feedbackCall = harness.last('POST', `${DETAIL_PATH}/feedback`);
    expect(feedbackCall?.body).toEqual({
      report_id: 'rep-001',
      conclusion_correct: 'yes',
      evidence_useful: 'yes',
      comment: '希望补充连接池监控指标',
    });
    expect(feedbackCall?.headers['x-csrf-token']).toBe('csrf-responder-token');
  });
});

describe('事件详情：加载、403/404/500 与重试', () => {
  it('加载中展示骨架屏与加载提示，完成后展示详情', async () => {
    let release: ((result: FakeResult) => void) | undefined;
    const gate = new Promise<FakeResult>((resolve) => {
      release = resolve;
    });
    installFetch(
      detailBackend('responder', {
        [`GET ${DETAIL_PATH}`]: () => gate,
        [`GET ${TIMELINE_PATH}`]: () => ({ body: { items: makeTimeline() } }),
      }),
    );

    renderApp(DETAIL_PATH);

    expect(await screen.findByText('正在加载事件详情…')).toBeInTheDocument();
    expect(screen.getAllByRole('link', { name: '事件中心' }).length).toBeGreaterThan(0);
    expect(screen.queryByRole('heading', { name: '诊断报告' })).not.toBeInTheDocument();

    release?.({ body: detailResponse(makeIncidentDetail()) });
    expect(
      await screen.findByRole('heading', { level: 1, name: 'payment-service 5xx 激增' }),
    ).toBeInTheDocument();
    expect(screen.queryByText('正在加载事件详情…')).not.toBeInTheDocument();
  });

  it('403：展示无权查看与错误码，不泄露事件内容；重新加载成功后恢复', async () => {
    const user = userEvent.setup();
    let forbidden = true;
    installFetch(
      detailBackend('responder', {
        [`GET ${DETAIL_PATH}`]: () =>
          forbidden
            ? apiError(403, 'FORBIDDEN', '无权访问该事件', 'req-detail-403')
            : { body: detailResponse(makeIncidentDetail()) },
        [`GET ${TIMELINE_PATH}`]: () =>
          forbidden
            ? apiError(403, 'FORBIDDEN', '无权访问该事件', 'req-detail-403')
            : { body: { items: makeTimeline() } },
      }),
    );

    renderApp(DETAIL_PATH);

    expect(await screen.findByRole('heading', { level: 1, name: '无权查看该事件' })).toBeInTheDocument();
    expect(screen.getByText(/当前账号没有查看该事件所需的权限（incidents:read）/)).toBeInTheDocument();
    expect(screen.getByText(/错误码 FORBIDDEN · 请求 ID req-detail-403/)).toBeInTheDocument();
    expect(screen.queryByText('payment-service 5xx 激增')).not.toBeInTheDocument();
    expect(screen.queryByRole('heading', { name: '诊断报告' })).not.toBeInTheDocument();
    expect(screen.getByRole('link', { name: '返回事件中心' })).toHaveAttribute('href', '/incidents');

    forbidden = false;
    await user.click(screen.getByRole('button', { name: /重新加载/ }));

    expect(
      await screen.findByRole('heading', { level: 1, name: 'payment-service 5xx 激增' }),
    ).toBeInTheDocument();
    expect(screen.queryByRole('heading', { name: '无权查看该事件' })).not.toBeInTheDocument();
  });

  it('404：展示未找到该事件，可返回事件中心或重新加载', async () => {
    installFetch(
      detailBackend('responder', {
        [`GET ${DETAIL_PATH}`]: () => apiError(404, 'INCIDENT_NOT_FOUND', '事件不存在', 'req-404'),
        [`GET ${TIMELINE_PATH}`]: () => apiError(404, 'INCIDENT_NOT_FOUND', '事件不存在', 'req-404'),
      }),
    );

    renderApp(DETAIL_PATH);

    expect(await screen.findByRole('heading', { level: 1, name: '未找到该事件' })).toBeInTheDocument();
    expect(screen.getByText(/该事件可能不存在、已被合并，或当前账号没有访问权限/)).toBeInTheDocument();
    expect(screen.getByRole('link', { name: '返回事件中心' })).toHaveAttribute('href', '/incidents');
    expect(screen.getByRole('button', { name: /重新加载/ })).toBeEnabled();
    expect(screen.queryByRole('heading', { name: '诊断报告' })).not.toBeInTheDocument();
  });

  it('500：展示加载失败、错误码与重试，重试成功后展示详情', async () => {
    const user = userEvent.setup();
    let failing = true;
    installFetch(
      detailBackend('responder', {
        [`GET ${DETAIL_PATH}`]: () =>
          failing
            ? apiError(500, 'INTERNAL_ERROR', '详情服务暂时不可用', 'req-detail-500')
            : { body: detailResponse(makeIncidentDetail()) },
        [`GET ${TIMELINE_PATH}`]: () =>
          failing
            ? apiError(500, 'INTERNAL_ERROR', '详情服务暂时不可用', 'req-detail-500')
            : { body: { items: makeTimeline() } },
      }),
    );

    renderApp(DETAIL_PATH);

    expect(
      await screen.findByRole('heading', { level: 1, name: '事件详情加载失败' }),
    ).toBeInTheDocument();
    expect(screen.getByText('详情服务暂时不可用')).toBeInTheDocument();
    expect(screen.getByText(/错误码 INTERNAL_ERROR · 请求 ID req-detail-500/)).toBeInTheDocument();
    expect(screen.getByRole('link', { name: '返回事件中心' })).toHaveAttribute('href', '/incidents');
    expect(screen.queryByRole('heading', { name: '诊断报告' })).not.toBeInTheDocument();

    failing = false;
    await user.click(screen.getByRole('button', { name: '重试' }));

    expect(
      await screen.findByRole('heading', { level: 1, name: 'payment-service 5xx 激增' }),
    ).toBeInTheDocument();
    expect(screen.getByRole('heading', { name: '诊断报告' })).toBeInTheDocument();
    expect(screen.queryByRole('heading', { name: '事件详情加载失败' })).not.toBeInTheDocument();
  });
});

describe('事件详情：只读边界', () => {
  it('报告/反馈/追问区域均不包含修复执行或审批入口；元数据展示全部事件信息', async () => {
    installFetch(detailBackend('admin', fullReportRoutes()));
    renderApp(DETAIL_PATH);
    await screen.findByRole('heading', { level: 1, name: 'payment-service 5xx 激增' });

    expectNoDangerousActions();
    // 页脚与表单的只读声明
    expect(screen.getByText(/不提供执行修复或审批入口/)).toBeInTheDocument();
    expect(screen.getByText(/工作台不会执行任何步骤/)).toBeInTheDocument();
    expect(screen.getByText(/仅创建只读调查/)).toBeInTheDocument();
    // 证据引用保持存在，但全部为只读查看
    expect(screen.getAllByRole('button', { name: /查看证据/ }).length).toBeGreaterThan(0);
  });
});
