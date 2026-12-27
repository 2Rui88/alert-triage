import { useMemo } from 'react';
import type { TimelineItem } from '../api/types';
import {
  formatDateTime,
  formatDateTimeFull,
  formatRelativeTime,
  parseDate,
} from '../lib/format';
import { actorTypeLabel } from '../lib/labels';
import { Alert } from './Alert';
import { Icon } from './Icon';
import { Spinner } from './Spinner';
import { ErrorState, StatePanel } from './StateViews';

export interface TimelinePanelProps {
  items: TimelineItem[];
  loading: boolean;
  error: unknown;
  onRetry: () => void;
  onOpenEvidence: (evidenceId: string) => void;
  /** 调查进行中（持续轮询）时显示持续更新提示。 */
  live?: boolean;
}

function itemTime(item: TimelineItem): number {
  const date = parseDate(item.occurred_at);
  return date ? date.getTime() : 0;
}

function TimelineSkeleton() {
  return (
    <div className="timeline-skeleton" role="status" aria-live="polite">
      <span className="sr-only">正在加载时间线…</span>
      {[0, 1, 2].map((index) => (
        <div key={index} className="timeline-skeleton__row">
          <div className="skeleton skeleton--line skeleton--tiny" />
          <div className="timeline-skeleton__body">
            <div className="skeleton skeleton--line skeleton--medium" />
            <div className="skeleton skeleton--line skeleton--short" />
          </div>
        </div>
      ))}
    </div>
  );
}

/** 调查时间线：按发生时间倒序展示（最新在前），以服务端本地化 title 为主，action 为次级标签。 */
export function TimelinePanel({
  items,
  loading,
  error,
  onRetry,
  onOpenEvidence,
  live = false,
}: TimelinePanelProps) {
  const sorted = useMemo(() => {
    return items
      .map((item, index) => ({ item, index }))
      .sort((left, right) => {
        const delta = itemTime(right.item) - itemTime(left.item);
        return delta !== 0 ? delta : right.index - left.index;
      })
      .map(({ item }) => item);
  }, [items]);

  return (
    <section className="card timeline-card" aria-labelledby="timeline-heading">
      <header className="card__head">
        <div>
          <p className="eyebrow">TIMELINE</p>
          <h2 id="timeline-heading" className="card__title">
            <Icon name="clock" size={17} />
            调查时间线
            {sorted.length > 0 ? <span className="count-pill">{sorted.length}</span> : null}
          </h2>
        </div>
        <div className="timeline-head__meta">
          {live ? (
            <span className="timeline-live" role="status">
              <Spinner size="sm" />
              持续更新
            </span>
          ) : null}
          {sorted.length > 0 ? <span className="muted-text">最新在前</span> : null}
        </div>
      </header>

      {loading && sorted.length === 0 ? (
        <TimelineSkeleton />
      ) : error && sorted.length === 0 ? (
        <ErrorState
          title="时间线加载失败"
          description={<p>没有获取到调查时间线，报告与其他内容不受影响。请稍后重试。</p>}
          error={error}
          onRetry={onRetry}
          compact
        />
      ) : sorted.length === 0 ? (
        <StatePanel
          tone="empty"
          icon="clock"
          title="暂无时间线记录"
          description={<p>调查运行产生的分诊、工具调用、证据记录与报告发布等事件会显示在这里。</p>}
          actions={
            <button type="button" className="btn btn--secondary btn--sm" onClick={onRetry}>
              <Icon name="refresh" size={14} />
              刷新时间线
            </button>
          }
          compact
        />
      ) : (
        <>
          {error ? (
            <Alert
              tone="warning"
              title="时间线刷新失败"
              action={
                <button type="button" className="btn btn--secondary btn--sm" onClick={onRetry}>
                  重试
                </button>
              }
            >
              <p>当前显示的是上次成功加载的内容，可能不是最新状态。</p>
            </Alert>
          ) : null}
          <ol className="timeline-list">
            {sorted.map((item) => {
              const title = item.title?.trim() || item.action?.trim() || '事件记录';
              const evidenceIds = Array.isArray(item.evidence_ids)
                ? item.evidence_ids.filter((id): id is string => typeof id === 'string' && id !== '')
                : [];
              const actor = [actorTypeLabel(item.actor_type), item.actor_id?.trim() || '']
                .filter(Boolean)
                .join(' · ');
              return (
                <li key={item.id} className="timeline-item">
                  <div className="timeline-item__time">
                    <time
                      dateTime={item.occurred_at ?? undefined}
                      title={item.occurred_at ? formatDateTimeFull(item.occurred_at) : undefined}
                    >
                      {formatDateTime(item.occurred_at)}
                    </time>
                    {item.occurred_at ? (
                      <span className="timeline-item__relative">{formatRelativeTime(item.occurred_at)}</span>
                    ) : null}
                  </div>
                  <div className="timeline-item__rail" aria-hidden="true">
                    <span className="timeline-item__dot" />
                  </div>
                  <div className="timeline-item__body">
                    <div className="timeline-item__head">
                      <h3 className="timeline-item__title">{title}</h3>
                      {item.action ? (
                        <code className="timeline-item__action mono">{item.action}</code>
                      ) : null}
                    </div>
                    {item.summary?.trim() ? (
                      <p className="timeline-item__summary">{item.summary}</p>
                    ) : null}
                    {item.run_id ? (
                      <p className="timeline-item__meta">
                        运行 <code className="mono break-all">{item.run_id}</code>
                      </p>
                    ) : null}
                    {actor !== '系统' && actor !== '' ? (
                      <p className="timeline-item__meta">操作者：{actor}</p>
                    ) : null}
                    {evidenceIds.length > 0 ? (
                      <div className="evidence-chips">
                        <span className="evidence-chips__label">相关证据</span>
                        {evidenceIds.map((evidenceId) => {
                          const shortId =
                            evidenceId.length > 18 ? `${evidenceId.slice(0, 14)}…` : evidenceId;
                          return (
                            <button
                              key={evidenceId}
                              type="button"
                              className="evidence-chip evidence-chip--sm"
                              onClick={() => onOpenEvidence(evidenceId)}
                              title={`查看证据 ${evidenceId}`}
                              aria-label={`查看证据（${evidenceId}）`}
                            >
                              <Icon name="file-text" size={12} />
                              <span className="mono">{shortId}</span>
                            </button>
                          );
                        })}
                      </div>
                    ) : null}
                  </div>
                </li>
              );
            })}
          </ol>
        </>
      )}
    </section>
  );
}
