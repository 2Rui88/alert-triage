import type { RunView } from '../api/types';
import { formatDateTime, formatDuration } from '../lib/format';
import {
  isActiveRunStatus,
  runKindLabel,
  stopReasonLabel,
  workflowStatusMeta,
} from '../lib/labels';
import { Alert } from './Alert';
import { WorkflowStatusBadge } from './Badges';
import { Icon } from './Icon';
import { Spinner } from './Spinner';

export interface RunStatusCardProps {
  run: RunView | null | undefined;
  headingId?: string;
  /** 是否正在自动轮询（由页面传入，通常等于运行处于 queued/running）。 */
  polling?: boolean;
}

function toStringValue(value: unknown): string {
  return typeof value === 'number' && Number.isFinite(value) ? String(value) : '';
}

/** 当前调查运行摘要：状态、请求、复杂度/处理器、耗时、Trace 与错误信息。 */
export function RunStatusCard({ run, headingId = 'run-heading', polling }: RunStatusCardProps) {
  const active = isActiveRunStatus(run?.status);
  const meta = workflowStatusMeta(run?.status);
  const duration =
    run?.started_at && run.finished_at ? formatDuration(run.started_at, run.finished_at) : null;
  const toolCalls = toStringValue(run?.usage?.tool_calls);
  const modelCalls = toStringValue(run?.usage?.model_calls);
  const hasUsage = toolCalls !== '' || modelCalls !== '';

  return (
    <section className="card run-card" aria-labelledby={headingId}>
      <header className="card__head">
        <div>
          <p className="eyebrow">INVESTIGATION</p>
          <h2 id={headingId} className="card__title">
            <Icon name="activity" size={17} />
            当前调查
          </h2>
        </div>
        {run ? <WorkflowStatusBadge status={run.status} /> : null}
      </header>

      {!run ? (
        <p className="muted-text">尚无调查运行记录。事件入队后会自动创建调查运行。</p>
      ) : (
        <div className="run-body">
          {active || polling ? (
            <div className="run-live" role="status" aria-live="polite">
              <Spinner size="sm" />
              <span>
                {run.status === 'queued'
                  ? '调查已排队，等待工作进程领取；页面会自动刷新。'
                  : '调查进行中，页面会自动刷新，无需手动操作。'}
              </span>
            </div>
          ) : null}

          <div className="run-request">
            <span className="field-label">调查请求</span>
            <p className="run-request__text">{run.request_text?.trim() || '—'}</p>
          </div>

          <dl className="meta-list">
            <div className="meta-list__row">
              <dt>运行类型</dt>
              <dd>{runKindLabel(run.kind)}</dd>
            </div>
            <div className="meta-list__row">
              <dt>复杂度</dt>
              <dd>{run.complexity ? run.complexity.toUpperCase() : '待分诊'}</dd>
            </div>
            <div className="meta-list__row">
              <dt>处理器</dt>
              <dd className="mono break-all">{run.handler?.trim() || '—'}</dd>
            </div>
            <div className="meta-list__row">
              <dt>创建时间</dt>
              <dd>
                {run.created_at ? (
                  <time dateTime={run.created_at}>{formatDateTime(run.created_at)}</time>
                ) : (
                  '—'
                )}
              </dd>
            </div>
            <div className="meta-list__row">
              <dt>开始时间</dt>
              <dd>
                {run.started_at ? (
                  <time dateTime={run.started_at}>{formatDateTime(run.started_at)}</time>
                ) : (
                  '—'
                )}
              </dd>
            </div>
            <div className="meta-list__row">
              <dt>结束时间</dt>
              <dd>
                {run.finished_at ? (
                  <time dateTime={run.finished_at}>{formatDateTime(run.finished_at)}</time>
                ) : (
                  '—'
                )}
              </dd>
            </div>
            {duration ? (
              <div className="meta-list__row">
                <dt>耗时</dt>
                <dd>{duration}</dd>
              </div>
            ) : null}
            {typeof run.attempt === 'number' && run.attempt > 1 ? (
              <div className="meta-list__row">
                <dt>尝试次数</dt>
                <dd>第 {run.attempt} 次</dd>
              </div>
            ) : null}
            {run.stop_reason ? (
              <div className="meta-list__row">
                <dt>停止原因</dt>
                <dd>{stopReasonLabel(run.stop_reason)}</dd>
              </div>
            ) : null}
            {hasUsage ? (
              <div className="meta-list__row">
                <dt>预算用量</dt>
                <dd>
                  {toolCalls !== '' ? `工具调用 ${toolCalls} 次` : ''}
                  {toolCalls !== '' && modelCalls !== '' ? ' · ' : ''}
                  {modelCalls !== '' ? `模型调用 ${modelCalls} 次` : ''}
                </dd>
              </div>
            ) : null}
            <div className="meta-list__row">
              <dt>运行 ID</dt>
              <dd className="mono break-all">{run.id || '—'}</dd>
            </div>
            {run.trace_id ? (
              <div className="meta-list__row">
                <dt>Trace ID</dt>
                <dd className="mono break-all">{run.trace_id}</dd>
              </div>
            ) : null}
          </dl>

          {run.error_code || run.error_message ? (
            <Alert tone="error" title="调查运行错误">
              {run.error_code ? <p className="mono">错误码：{run.error_code}</p> : null}
              {run.error_message ? <p>{run.error_message}</p> : null}
            </Alert>
          ) : null}

          {!active && meta.label === '未知状态' && run.status ? (
            <p className="muted-text">运行状态“{run.status}”未在已知枚举中，请以服务端最新状态为准。</p>
          ) : null}
        </div>
      )}
    </section>
  );
}
