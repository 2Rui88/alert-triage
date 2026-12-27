import type { IncidentDetail } from '../api/types';
import { stopReasonLabel } from '../lib/labels';
import { Alert } from './Alert';
import { Icon } from './Icon';
import { Spinner } from './Spinner';
import { StatePanel } from './StateViews';

export type ReportStateKind =
  | 'active'
  | 'clarify'
  | 'insufficient'
  | 'failed'
  | 'out_of_scope'
  | 'cancelled'
  | 'no_run'
  | 'missing_report';

/**
 * 在“尚无报告”时根据运行状态推导应展示的状态。
 * 只有具备权限且已登录的用户能看到页面；这里不渲染任何执行/审批入口。
 */
// eslint-disable-next-line react-refresh/only-export-components -- 纯函数导出便于单元测试与页面复用。
export function resolveReportState(incident: IncidentDetail): ReportStateKind {
  const run = incident.latest_run ?? null;
  const runStatus = typeof run?.status === 'string' ? run.status.trim() : '';
  if (runStatus) {
    switch (runStatus) {
      case 'queued':
      case 'running':
        return 'active';
      case 'needs_clarification':
        return 'clarify';
      case 'evidence_insufficient':
        return 'insufficient';
      case 'failed':
        return 'failed';
      case 'out_of_scope':
        return 'out_of_scope';
      case 'cancelled':
        return 'cancelled';
      case 'completed':
        return 'missing_report';
      default:
        break;
    }
  }

  switch (incident.status ?? '') {
    case 'needs_clarification':
      return 'clarify';
    case 'evidence_insufficient':
      return 'insufficient';
    case 'failed':
      return 'failed';
    case 'out_of_scope':
      return 'out_of_scope';
    case 'report_ready':
      return 'missing_report';
    case 'open':
    case 'investigating':
      return run ? 'active' : 'no_run';
    default:
      return run ? 'missing_report' : 'no_run';
  }
}

export interface ReportStateProps {
  incident: IncidentDetail;
  onRefresh?: () => void;
  refreshing?: boolean;
}

function RefreshAction({ onRefresh, refreshing }: { onRefresh?: () => void; refreshing?: boolean }) {
  if (!onRefresh) return null;
  return (
    <button
      type="button"
      className="btn btn--secondary"
      onClick={onRefresh}
      disabled={refreshing === true}
    >
      {refreshing ? <Spinner size="sm" /> : <Icon name="refresh" size={15} />}
      {refreshing ? '正在刷新…' : '刷新状态'}
    </button>
  );
}

/**
 * 报告尚未生成时的状态面板：调查中 / 证据不足 / 待澄清 / 失败 / 范围外 / 已取消 / 尚无运行。
 */
export function ReportState({ incident, onRefresh, refreshing }: ReportStateProps) {
  const kind = resolveReportState(incident);
  const run = incident.latest_run ?? null;
  const refreshAction = <RefreshAction onRefresh={onRefresh} refreshing={refreshing} />;

  if (kind === 'active') {
    const queued = run?.status === 'queued' || incident.status === 'open';
    return (
      <section
        className="card report-state-card report-state-card--active"
        aria-label="报告状态：调查进行中"
        role="status"
        aria-live="polite"
      >
        <div className="report-state__pulse" aria-hidden="true">
          <Spinner size="lg" />
        </div>
        <p className="eyebrow">INVESTIGATION IN PROGRESS</p>
        <h2 className="report-state__title">
          {queued ? '调查已排队，即将开始' : '调查正在进行，报告尚未生成'}
        </h2>
        <p className="report-state__desc">
          {queued
            ? '事件已进入调查队列，等待工作进程领取。分诊、只读工具取证与报告校验完成后，本区域会自动展示诊断报告。'
            : '智能体正在按分诊确定的范围调用只读工具、收集并校验证据。报告发布后会自动出现在这里，无需手动刷新。'}
        </p>
        <p className="report-state__hint">
          <Icon name="refresh" size={14} />
          页面每 3 秒自动刷新一次；也可以点击右上角“刷新”立即查看最新状态。离开本页后调查仍会在后台继续。
        </p>
        {run?.request_text ? (
          <div className="report-state__request">
            <span className="field-label">本轮调查请求</span>
            <p>{run.request_text}</p>
          </div>
        ) : null}
      </section>
    );
  }

  if (kind === 'clarify') {
    const message =
      incident.clarification_message?.trim() ||
      run?.clarification_message?.trim() ||
      '当前信息不足以确定调查方向，请补充现象、发生时间或受影响的对象。';
    return (
      <section className="card report-state-card" aria-label="报告状态：需要补充信息">
        <StatePanel
          tone="info"
          icon="help-circle"
          title="需要你补充信息"
          headingAs="h2"
          description={
            <>
              <p>本轮调查没有足够的上下文继续。请根据下方提示，在“继续追问”中补充信息；提交后会开启新一轮只读调查。</p>
              <blockquote className="clarify-quote">{message}</blockquote>
            </>
          }
          actions={refreshAction}
        />
      </section>
    );
  }

  if (kind === 'insufficient') {
    const stop = run?.stop_reason ? stopReasonLabel(run.stop_reason) : null;
    return (
      <section className="card report-state-card" aria-label="报告状态：证据不足">
        <StatePanel
          tone="empty"
          icon="alert-circle"
          title="证据不足，暂无可发布报告"
          headingAs="h2"
          description={
            <>
              <p>
                本轮调查未能收集到足够证据形成可校验的结论，因此没有发布诊断报告。
                请查看时间线了解已执行的只读查询与观察缺口，并在下方补充线索后继续追问。
              </p>
              <Alert tone="warning" title="请勿据此推断根因">
                <p>没有报告不代表系统没有故障，也不代表某个原因已被排除；请以可观测数据与人工判断为准。</p>
              </Alert>
            </>
          }
          details={
            run?.error_code || stop ? (
              <p className="state-meta">
                {stop ? `停止原因：${stop}` : ''}
                {stop && run?.error_code ? ' · ' : ''}
                {run?.error_code ? `错误码：${run.error_code}` : ''}
              </p>
            ) : null
          }
          actions={refreshAction}
        />
      </section>
    );
  }

  if (kind === 'failed') {
    return (
      <section className="card report-state-card" aria-label="报告状态：调查失败">
        <StatePanel
          tone="error"
          icon="alert-triangle"
          title="调查未能完成"
          headingAs="h2"
          description={
            <p>
              调查运行遇到错误并已终止，当前没有可展示的报告。你可以稍后刷新查看是否已重试成功，或在下方补充线索后发起新一轮追问调查。
            </p>
          }
          details={
            run?.error_code || run?.error_message ? (
              <div className="state-error-detail">
                {run?.error_code ? (
                  <p>
                    错误码：<code className="mono">{run.error_code}</code>
                  </p>
                ) : null}
                {run?.error_message ? <p>{run.error_message}</p> : null}
              </div>
            ) : null
          }
          actions={refreshAction}
        />
      </section>
    );
  }

  if (kind === 'out_of_scope') {
    return (
      <section className="card report-state-card" aria-label="报告状态：超出本期范围">
        <StatePanel
          tone="empty"
          icon="shield"
          title="超出本期支持范围"
          headingAs="h2"
          description={
            <p>
              该请求属于 C3 复杂协同或写操作范畴。阶段 1 仅支持 C1/C2 的只读排障，不会执行任何变更，也不会生成诊断报告。
              如仍需帮助，可缩小问题范围后重新提交只读排查请求。
            </p>
          }
          actions={refreshAction}
        />
      </section>
    );
  }

  if (kind === 'cancelled') {
    return (
      <section className="card report-state-card" aria-label="报告状态：调查已取消">
        <StatePanel
          tone="empty"
          icon="clock"
          title="调查已取消"
          headingAs="h2"
          description={<p>本轮调查已取消，未生成报告。你可以刷新查看最新状态，或在下方追问框重新发起调查。</p>}
          actions={refreshAction}
        />
      </section>
    );
  }

  if (kind === 'missing_report') {
    return (
      <section className="card report-state-card" aria-label="报告状态：报告暂未生成">
        <StatePanel
          tone="info"
          icon="file-text"
          title="报告暂未生成"
          headingAs="h2"
          description={
            <p>
              调查运行已结束，但当前未获取到可展示的报告。报告可能仍在发布中，或未通过发布校验；请稍后刷新。
              若长时间没有报告，可查看时间线或补充线索后追问。
            </p>
          }
          actions={refreshAction}
        />
      </section>
    );
  }

  return (
    <section className="card report-state-card" aria-label="报告状态：尚无调查记录">
      <StatePanel
        tone="empty"
        icon="inbox"
        title="尚无调查记录"
        headingAs="h2"
        description={
          <p>该事件尚未关联调查运行，可能仍在入队。请稍后刷新；如果长时间没有进展，请联系值班管理员。</p>
        }
        actions={refreshAction}
      />
    </section>
  );
}
