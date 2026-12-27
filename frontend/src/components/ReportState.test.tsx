import { render, screen } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import { describe, expect, it, vi } from 'vitest';
import type { IncidentDetail } from '../api/types';
import { ReportState, resolveReportState, type ReportStateKind } from './ReportState';
import { makeIncidentDetail, makeRun } from '../test/fakeApi';

function build(overrides: Partial<IncidentDetail>): IncidentDetail {
  return makeIncidentDetail({ report: null, ...overrides });
}

const RUN_STATUS_CASES: ReadonlyArray<[string, string, ReportStateKind]> = [
  ['queued', 'investigating', 'active'],
  ['running', 'investigating', 'active'],
  ['needs_clarification', 'needs_clarification', 'clarify'],
  ['evidence_insufficient', 'evidence_insufficient', 'insufficient'],
  ['failed', 'failed', 'failed'],
  ['out_of_scope', 'out_of_scope', 'out_of_scope'],
  ['cancelled', 'failed', 'cancelled'],
  ['completed', 'report_ready', 'missing_report'],
];

describe('resolveReportState：按运行/事件状态选择报告区展示', () => {
  it.each(RUN_STATUS_CASES)('运行状态 %s → %s', (runStatus, incidentStatus, expected) => {
    const incident = build({
      status: incidentStatus,
      latest_run: makeRun({ status: runStatus }),
    });
    expect(resolveReportState(incident)).toBe(expected);
  });

  it('没有 latest_run 时回退到事件状态', () => {
    expect(resolveReportState(build({ latest_run: null, status: 'open' }))).toBe('no_run');
    expect(resolveReportState(build({ latest_run: null, status: 'investigating' }))).toBe('no_run');
    expect(resolveReportState(build({ latest_run: null, status: 'needs_clarification' }))).toBe(
      'clarify',
    );
    expect(resolveReportState(build({ latest_run: null, status: 'evidence_insufficient' }))).toBe(
      'insufficient',
    );
    expect(resolveReportState(build({ latest_run: null, status: 'failed' }))).toBe('failed');
    expect(resolveReportState(build({ latest_run: null, status: 'out_of_scope' }))).toBe(
      'out_of_scope',
    );
    expect(resolveReportState(build({ latest_run: null, status: 'report_ready' }))).toBe(
      'missing_report',
    );
    expect(resolveReportState(build({ latest_run: null, status: 'unknown_status' }))).toBe(
      'no_run',
    );
  });

  it('运行状态缺失时回退到事件状态；未知事件状态不崩溃', () => {
    expect(
      resolveReportState(build({ status: 'report_ready', latest_run: makeRun({ status: null }) })),
    ).toBe('missing_report');
    expect(
      resolveReportState(build({ status: 'weird', latest_run: makeRun({ status: 'weird' }) })),
    ).toBe('missing_report');
    expect(resolveReportState(build({ status: 'weird', latest_run: null }))).toBe('no_run');
  });
});

describe('ReportState：无报告时的状态面板', () => {
  it('调查中：展示自动刷新提示与本轮请求', () => {
    render(
      <ReportState
        incident={build({
          status: 'investigating',
          latest_run: makeRun({ status: 'running', request_text: '请核查连接池等待情况' }),
        })}
        onRefresh={vi.fn()}
      />,
    );
    expect(screen.getByText('调查正在进行，报告尚未生成')).toBeInTheDocument();
    expect(screen.getByText(/页面每 3 秒自动刷新一次/)).toBeInTheDocument();
    expect(screen.getByText('请核查连接池等待情况')).toBeInTheDocument();
    expect(screen.getByText('本轮调查请求')).toBeInTheDocument();
  });

  it('排队中：展示排队说明', () => {
    render(
      <ReportState
        incident={build({
          status: 'investigating',
          latest_run: makeRun({ status: 'queued' }),
        })}
      />,
    );
    expect(screen.getByText('调查已排队，即将开始')).toBeInTheDocument();
    expect(screen.getByText(/事件已进入调查队列/)).toBeInTheDocument();
  });

  it('需要澄清：展示澄清问题并提示到追问框补充', () => {
    render(
      <ReportState
        incident={build({
          status: 'needs_clarification',
          latest_run: makeRun({
            status: 'needs_clarification',
            clarification_message: '请补充故障发生的时间段与受影响接口。',
          }),
        })}
      />,
    );
    expect(screen.getByText('需要你补充信息')).toBeInTheDocument();
    expect(screen.getByText('请补充故障发生的时间段与受影响接口。')).toBeInTheDocument();
    expect(screen.getByText(/在“继续追问”中补充信息/)).toBeInTheDocument();
  });

  it('证据不足：展示停止原因/错误码，并明确提示不得据此推断根因', () => {
    render(
      <ReportState
        incident={build({
          status: 'evidence_insufficient',
          latest_run: makeRun({
            status: 'evidence_insufficient',
            stop_reason: 'budget_exhausted',
            error_code: 'BUDGET_EXHAUSTED',
          }),
        })}
      />,
    );
    expect(screen.getByText('证据不足，暂无可发布报告')).toBeInTheDocument();
    expect(screen.getByText(/请勿据此推断根因/)).toBeInTheDocument();
    expect(screen.getByText(/停止原因：调查预算耗尽/)).toBeInTheDocument();
    expect(screen.getByText(/错误码：BUDGET_EXHAUSTED/)).toBeInTheDocument();
  });

  it('失败：展示错误码与错误信息', () => {
    render(
      <ReportState
        incident={build({
          status: 'failed',
          latest_run: makeRun({
            status: 'failed',
            error_code: 'TOOL_UNAVAILABLE',
            error_message: '日志数据源暂时不可用，调查已终止。',
          }),
        })}
      />,
    );
    expect(screen.getByText('调查未能完成')).toBeInTheDocument();
    expect(screen.getByText('TOOL_UNAVAILABLE')).toBeInTheDocument();
    expect(screen.getByText('日志数据源暂时不可用，调查已终止。')).toBeInTheDocument();
  });

  it('超出范围：说明阶段 1 仅支持 C1/C2 只读排障，不提供执行入口', () => {
    render(
      <ReportState
        incident={build({ status: 'out_of_scope', latest_run: makeRun({ status: 'out_of_scope' }) })}
      />,
    );
    expect(screen.getByText('超出本期支持范围')).toBeInTheDocument();
    expect(screen.getByText(/阶段 1 仅支持 C1\/C2 的只读排障/)).toBeInTheDocument();
    expect(screen.getByText(/不会执行任何变更/)).toBeInTheDocument();
  });

  it('已取消 / 报告暂未生成 / 尚无调查记录 三种状态', () => {
    const { unmount } = render(
      <ReportState
        incident={build({ status: 'failed', latest_run: makeRun({ status: 'cancelled' }) })}
      />,
    );
    expect(screen.getByText('调查已取消')).toBeInTheDocument();
    unmount();

    const second = render(
      <ReportState
        incident={build({ status: 'report_ready', latest_run: makeRun({ status: 'completed' }) })}
      />,
    );
    expect(screen.getByText('报告暂未生成')).toBeInTheDocument();
    second.unmount();

    render(
      <ReportState
        incident={build({ status: 'open', latest_run: null, description: '描述' })}
      />,
    );
    expect(screen.getByText('尚无调查记录')).toBeInTheDocument();
  });

  it('刷新按钮可用/禁用态与回调', async () => {
    const user = userEvent.setup();
    const onRefresh = vi.fn();
    const { rerender } = render(
      <ReportState
        incident={build({
          status: 'failed',
          latest_run: makeRun({ status: 'failed', error_code: 'X' }),
        })}
        onRefresh={onRefresh}
        refreshing={false}
      />,
    );
    const button = screen.getByRole('button', { name: /刷新状态/ });
    await user.click(button);
    expect(onRefresh).toHaveBeenCalledTimes(1);

    rerender(
      <ReportState
        incident={build({
          status: 'failed',
          latest_run: makeRun({ status: 'failed', error_code: 'X' }),
        })}
        onRefresh={onRefresh}
        refreshing
      />,
    );
    expect(screen.getByRole('button', { name: /正在刷新/ })).toBeDisabled();
  });

  it('任何状态都不渲染执行修复/审批/变更类操作按钮', () => {
    const statuses = [
      'queued',
      'running',
      'needs_clarification',
      'evidence_insufficient',
      'failed',
      'out_of_scope',
      'cancelled',
    ];
    for (const status of statuses) {
      const { unmount } = render(
        <ReportState
          incident={build({
            status: 'investigating',
            latest_run: makeRun({ status, error_code: 'E' }),
          })}
          onRefresh={vi.fn()}
        />,
      );
      const labels = screen.queryAllByRole('button').map((button) => button.textContent ?? '');
      for (const label of labels) {
        expect(label).not.toMatch(/执行|修复|批准|审批|同意|回滚|变更/);
      }
      unmount();
    }
  });
});
