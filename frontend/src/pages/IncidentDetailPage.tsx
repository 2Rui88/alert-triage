import { useCallback, useMemo, useState } from 'react';
import { Link, useParams } from 'react-router-dom';
import * as api from '../api/endpoints';
import { isApiError } from '../api/http';
import type {
  AskQuestionResponse,
  EvidenceReference,
  FeedbackPayload,
  FeedbackResponse,
} from '../api/types';
import { useAuth } from '../auth/AuthContext';
import { Alert } from '../components/Alert';
import { AskForm } from '../components/AskForm';
import {
  Badge,
  IncidentStatusBadge,
  ManualBadge,
  SeverityBadge,
} from '../components/Badges';
import { CopyButton } from '../components/CopyButton';
import { EvidenceDrawer } from '../components/EvidenceDrawer';
import { FeedbackForm } from '../components/FeedbackForm';
import { Icon } from '../components/Icon';
import { ReportState } from '../components/ReportState';
import { ReportView } from '../components/ReportView';
import { RunStatusCard } from '../components/RunStatusCard';
import { Spinner } from '../components/Spinner';
import {
  ErrorState,
  ForbiddenState,
  InlineLoader,
  NotFoundState,
} from '../components/StateViews';
import { TimelinePanel } from '../components/TimelinePanel';
import { TriageSummary } from '../components/TriageSummary';
import { useDocumentTitle } from '../hooks/useDocumentTitle';
import { useIncidentDetail } from '../hooks/useIncidentDetail';
import {
  formatDateTime,
  formatDateTimeFull,
  formatRelativeTime,
  formatUpdatedAt,
} from '../lib/format';
import {
  environmentDisplay,
  environmentLabel,
  severityMeta,
  stopReasonLabel,
} from '../lib/labels';
import { PERMISSIONS, hasPermission } from '../lib/permissions';

function BackToIncidents({ primary = false }: { primary?: boolean }) {
  return (
    <Link to="/incidents" className={`btn ${primary ? 'btn--primary' : 'btn--secondary'}`}>
      <Icon name="arrow-left" size={15} />
      返回事件中心
    </Link>
  );
}

function BackToEventsLink() {
  return (
    <Link to="/incidents" className="back-link">
      <Icon name="arrow-left" size={15} />
      事件中心
    </Link>
  );
}

function DetailSkeleton() {
  return (
    <div className="card detail-loading" role="status" aria-live="polite">
      <InlineLoader label="正在加载事件详情…" />
      <div className="detail-loading__grid" aria-hidden="true">
        <div className="detail-loading__main">
          <div className="skeleton skeleton--line skeleton--pill" />
          <div className="skeleton skeleton--line skeleton--medium" />
          <div className="skeleton skeleton--line skeleton--short" />
          <div className="skeleton skeleton--block" />
          <div className="skeleton skeleton--line" />
          <div className="skeleton skeleton--line skeleton--medium" />
        </div>
        <div className="detail-loading__side">
          <div className="skeleton skeleton--line skeleton--short" />
          <div className="skeleton skeleton--line skeleton--medium" />
          <div className="skeleton skeleton--line" />
          <div className="skeleton skeleton--block" />
        </div>
      </div>
    </div>
  );
}

/**
 * 事件详情工作台：状态、分诊摘要、当前报告（或调查中/证据不足/澄清/失败/范围外状态）、
 * 证据抽屉、时间线、追问与反馈。所有写操作仅限“发起只读调查/提交反馈”，
 * 不包含任何执行修复、审批或变更入口。
 */
export function IncidentDetailPage() {
  const params = useParams<{ id: string }>();
  const incidentId = (params.id ?? '').trim();
  const { user } = useAuth();
  const {
    incident,
    timeline,
    loading,
    error,
    timelineLoading,
    timelineError,
    refreshing,
    refreshError,
    lastUpdatedAt,
    polling,
    reload,
    retryTimeline,
    notifyAskAccepted,
  } = useIncidentDetail(incidentId);

  const [evidenceId, setEvidenceId] = useState<string | null>(null);

  const headingTitle = incident?.title?.trim() || '事件详情';
  useDocumentTitle(incident ? headingTitle : '事件详情');

  const canAsk = hasPermission(user, PERMISSIONS.incidentsAsk);
  const canGiveFeedback = hasPermission(user, PERMISSIONS.incidentsFeedback);

  const evidenceMap = useMemo(() => {
    const map = new Map<string, EvidenceReference>();
    const refs = incident?.report?.evidence_refs;
    if (Array.isArray(refs)) {
      for (const ref of refs) {
        if (ref && typeof ref.evidence_id === 'string' && ref.evidence_id !== '') {
          map.set(ref.evidence_id, ref);
        }
      }
    }
    return map;
  }, [incident?.report?.evidence_refs]);

  const openEvidence = useCallback((id: string) => {
    const normalized = typeof id === 'string' ? id.trim() : '';
    if (normalized !== '') setEvidenceId(normalized);
  }, []);

  const closeEvidence = useCallback(() => setEvidenceId(null), []);

  const handleRefresh = useCallback(() => {
    void reload();
  }, [reload]);

  const handleAsk = useCallback(
    (question: string, idempotencyKey: string): Promise<AskQuestionResponse> => {
      return api.askQuestion(incidentId, question, idempotencyKey);
    },
    [incidentId],
  );

  const handleAskAccepted = useCallback(
    (response: AskQuestionResponse) => {
      // 让新一轮运行尽快进入轮询视野：先登记 pending watch，再静默刷新一次。
      notifyAskAccepted(response.run_id);
      void reload({ silent: true });
    },
    [notifyAskAccepted, reload],
  );

  const handleFeedback = useCallback(
    (payload: FeedbackPayload): Promise<FeedbackResponse> => {
      return api.submitFeedback(incidentId, payload);
    },
    [incidentId],
  );

  /* ----------------------------- 异常与加载态 ----------------------------- */

  if (loading && !incident) {
    return (
      <div className="container page">
        <div className="detail-toolbar">
          <BackToEventsLink />
        </div>
        <DetailSkeleton />
      </div>
    );
  }

  if (!incident) {
    const status = isApiError(error) ? error.status : null;
    return (
      <div className="container page">
        <div className="detail-toolbar">
          <BackToEventsLink />
        </div>
        {status === 403 ? (
          <div className="state-card">
            <ForbiddenState
              headingAs="h1"
              title="无权查看该事件"
              description="当前账号没有查看该事件所需的权限（incidents:read），或该事件不在你的服务范围内。请确认你使用的账号角色；如权限刚被调整，可重新加载或退出后重新登录。"
              error={error}
              actions={
                <>
                  <button
                    type="button"
                    className="btn btn--primary"
                    onClick={() => void reload()}
                  >
                    <Icon name="refresh" size={15} />
                    重新加载
                  </button>
                  <BackToIncidents />
                </>
              }
            />
          </div>
        ) : status === 404 || incidentId === '' ? (
          <div className="state-card">
            <NotFoundState
              headingAs="h1"
              title="未找到该事件"
              description="该事件可能不存在、已被合并，或当前账号没有访问权限。请返回事件中心重新选择。"
              actions={
                <>
                  <BackToIncidents primary />
                  <button
                    type="button"
                    className="btn btn--secondary"
                    onClick={() => void reload()}
                  >
                    <Icon name="refresh" size={15} />
                    重新加载
                  </button>
                </>
              }
            />
          </div>
        ) : (
          <div className="state-card">
            <ErrorState
              headingAs="h1"
              title="事件详情加载失败"
              description={
                <p>
                  没有成功获取该事件的详情，请稍后重试。如果问题持续存在，请将下方错误码与请求 ID 提供给值班管理员。
                </p>
              }
              error={error}
              onRetry={() => void reload()}
              actions={<BackToIncidents />}
            />
          </div>
        )}
      </div>
    );
  }

  /* ------------------------------- 正常详情 ------------------------------- */

  const title = incident.title?.trim() || '未命名事件';
  const number = incident.incident_number?.trim() || incident.id;
  const description = incident.description?.trim() || '';
  const report = incident.report ?? null;
  const reportId = report && typeof report.id === 'string' ? report.id : '';
  const run = incident.latest_run ?? null;
  const runStatus = run?.status ?? '';
  const runActive = runStatus === 'queued' || runStatus === 'running';
  const showFeedback = canGiveFeedback && reportId !== '';
  const showReadOnlyNotice = !canAsk && !canGiveFeedback;
  const showFeedbackPendingNote = canGiveFeedback && canAsk && reportId === '';
  const alertCount =
    typeof incident.alert_count === 'number' && Number.isFinite(incident.alert_count)
      ? `${incident.alert_count} 条`
      : '—';
  const updatedLabel = lastUpdatedAt ? `更新于 ${formatUpdatedAt(lastUpdatedAt)}` : '';
  const descriptionSource = incident.source?.trim() || '—';

  return (
    <div className="container page incident-detail">
      <div className="detail-toolbar">
        <BackToEventsLink />
        <div className="detail-toolbar__right">
          {polling ? (
            <span className="polling-indicator" role="status">
              <Spinner size="sm" />
              {runActive ? '调查进行中 · 每 3 秒自动刷新' : '等待新一轮调查 · 自动刷新中'}
            </span>
          ) : null}
          {updatedLabel ? (
            <span className="updated-at" title="最近一次成功获取最新数据的时间">
              {updatedLabel}
            </span>
          ) : null}
          <button
            type="button"
            className="btn btn--secondary"
            onClick={handleRefresh}
            disabled={refreshing || loading}
            aria-label="刷新事件详情"
          >
            {refreshing ? <Spinner size="sm" /> : <Icon name="refresh" size={16} />}
            {refreshing ? '刷新中…' : '刷新'}
          </button>
        </div>
      </div>

      {refreshError ? (
        <Alert
          tone="warning"
          title="刷新事件详情失败"
          action={
            <button type="button" className="btn btn--secondary btn--sm" onClick={handleRefresh}>
              <Icon name="refresh" size={14} />
              重试
            </button>
          }
        >
          <p>
            当前显示的是上次成功加载的内容，可能不是最新状态。调查仍在后台继续，稍后会自动重试。
            {isApiError(refreshError) ? (
              <span className="alert__trace">
                {' '}
                错误码 {refreshError.code}
                {refreshError.requestId ? ` · 请求 ID ${refreshError.requestId}` : ''}
              </span>
            ) : null}
          </p>
        </Alert>
      ) : null}

      <header className="card incident-hero" aria-labelledby="incident-heading">
        <div className="incident-hero__top">
          <div className="incident-hero__main">
            <p className="incident-hero__number mono">
              <span className="incident-hero__number-label">事件编号</span>
              <span>{number}</span>
            </p>
            <div className="incident-hero__title-row">
              <h1 id="incident-heading" className="page-title incident-hero__title">
                {title}
              </h1>
              <div className="badge-row incident-hero__badges">
                <SeverityBadge severity={incident.severity} />
                <IncidentStatusBadge status={incident.status} />
                <ManualBadge isManual={incident.is_manual} />
                {incident.is_simulated && !incident.is_manual ? (
                  <Badge
                    tone="purple"
                    className="badge--sm"
                    title="该事件来自模拟/夹具数据，不代表真实线上告警。"
                  >
                    模拟数据
                  </Badge>
                ) : null}
              </div>
            </div>
            {description ? (
              <p className="incident-hero__desc">{description}</p>
            ) : (
              <p className="incident-hero__desc muted-text">该事件没有提供补充描述。</p>
            )}
          </div>
        </div>

        <dl className="meta-grid incident-meta">
          <div className="meta-grid__item">
            <dt>服务</dt>
            <dd className="mono break-all">{incident.service?.trim() || '—'}</dd>
          </div>
          <div className="meta-grid__item">
            <dt>环境</dt>
            <dd>{environmentDisplay(incident.environment)}</dd>
          </div>
          <div className="meta-grid__item">
            <dt>最严重级别</dt>
            <dd>{severityMeta(incident.severity).label}</dd>
          </div>
          <div className="meta-grid__item">
            <dt>告警来源</dt>
            <dd className="break-all">{descriptionSource}</dd>
          </div>
          <div className="meta-grid__item">
            <dt>告警数量</dt>
            <dd>{alertCount}</dd>
          </div>
          <div className="meta-grid__item">
            <dt>首次发生</dt>
            <dd>
              {incident.first_seen_at ? (
                <time
                  dateTime={incident.first_seen_at}
                  title={formatDateTimeFull(incident.first_seen_at)}
                >
                  {formatDateTime(incident.first_seen_at)}
                </time>
              ) : (
                '—'
              )}
            </dd>
          </div>
          <div className="meta-grid__item">
            <dt>最近发生</dt>
            <dd>
              {incident.last_seen_at ? (
                <time
                  dateTime={incident.last_seen_at}
                  title={formatDateTimeFull(incident.last_seen_at)}
                >
                  {formatDateTime(incident.last_seen_at)} · {formatRelativeTime(incident.last_seen_at)}
                </time>
              ) : (
                '—'
              )}
            </dd>
          </div>
          <div className="meta-grid__item">
            <dt>创建时间</dt>
            <dd>
              {incident.created_at ? (
                <time
                  dateTime={incident.created_at}
                  title={formatDateTimeFull(incident.created_at)}
                >
                  {formatDateTime(incident.created_at)}
                </time>
              ) : (
                '—'
              )}
            </dd>
          </div>
          <div className="meta-grid__item">
            <dt>最近更新</dt>
            <dd>
              {incident.updated_at ? (
                <time
                  dateTime={incident.updated_at}
                  title={formatDateTimeFull(incident.updated_at)}
                >
                  {formatDateTime(incident.updated_at)} · {formatRelativeTime(incident.updated_at)}
                </time>
              ) : (
                '—'
              )}
            </dd>
          </div>
          <div className="meta-grid__item meta-grid__item--wide">
            <dt>事件 ID</dt>
            <dd className="hash-row">
              <code className="mono break-all">{incident.id}</code>
              <CopyButton text={incident.id} label="复制 ID" />
            </dd>
          </div>
        </dl>
      </header>

      <div className="detail-grid">
        <div className="detail-main" aria-busy={refreshing}>
          {report ? (
            <ReportView report={report} onOpenEvidence={openEvidence} />
          ) : (
            <ReportState
              incident={incident}
              onRefresh={handleRefresh}
              refreshing={refreshing}
            />
          )}

          {showFeedback ? (
            <FeedbackForm reportId={reportId} onSubmit={handleFeedback} />
          ) : null}

          {showFeedbackPendingNote ? (
            <p className="detail-note">
              <Icon name="info" size={15} />
              报告生成后，你可以对其结论与证据的有用性提交反馈。
            </p>
          ) : null}

          <TimelinePanel
            items={timeline}
            loading={timelineLoading}
            error={timelineError}
            onRetry={retryTimeline}
            onOpenEvidence={openEvidence}
            live={polling}
          />

          {canAsk ? (
            <AskForm onSubmit={handleAsk} onAccepted={handleAskAccepted} />
          ) : null}

          {showReadOnlyNotice ? (
            <section className="card readonly-card" aria-labelledby="readonly-heading">
              <span className="readonly-card__icon" aria-hidden="true">
                <Icon name="lock" size={20} />
              </span>
              <div>
                <h2 id="readonly-heading" className="readonly-card__title">
                  只读视图
                </h2>
                <p className="readonly-card__text">
                  当前账号仅具备查看权限，不能发起追问或提交反馈。你仍可查看报告、证据与时间线；如需进一步调查，请联系值班响应人或管理员。
                </p>
              </div>
            </section>
          ) : null}

          {!canAsk && canGiveFeedback ? (
            <p className="detail-note">
              <Icon name="info" size={15} />
              当前账号没有发起追问的权限（需要 incidents:ask）；你仍可在报告生成后提交反馈。
            </p>
          ) : null}
        </div>

        <aside className="detail-side" aria-label="调查上下文">
          <RunStatusCard run={run} polling={polling} />
          <TriageSummary triage={run?.triage} />
          {run?.clarification_message && !report ? (
            <section className="card context-note-card" aria-labelledby="clarification-note-heading">
              <h2 id="clarification-note-heading" className="card__title card__title--sm">
                <Icon name="help-circle" size={16} />
                待补充的澄清信息
              </h2>
              <p className="context-note-card__text">{run.clarification_message}</p>
            </section>
          ) : null}
          {run?.stop_reason && !report && !runActive ? (
            <p className="detail-note">
              <Icon name="info" size={15} />
              本轮调查停止原因：{stopReasonLabel(run.stop_reason)}
              {run.error_code ? `（错误码 ${run.error_code}）` : ''}
            </p>
          ) : null}
          {incident.environment ? (
            <p className="detail-note detail-note--quiet">
              <Icon name="shield" size={15} />
              本页仅展示只读诊断信息；环境：{environmentLabel(incident.environment)}。工作台不会执行任何变更或审批。
            </p>
          ) : null}
        </aside>
      </div>

      {evidenceId ? (
        <EvidenceDrawer
          key={evidenceId}
          incidentId={incident.id}
          evidenceId={evidenceId}
          reference={evidenceMap.get(evidenceId) ?? null}
          onClose={closeEvidence}
        />
      ) : null}
    </div>
  );
}

export default IncidentDetailPage;
