import { useCallback, useEffect, useMemo, useRef, useState, type FormEvent } from 'react';
import { Link, useSearchParams } from 'react-router-dom';
import * as api from '../api/endpoints';
import { isAbortError, isApiError } from '../api/http';
import type { IncidentSummary } from '../api/types';
import { Alert } from '../components/Alert';
import {
  IncidentStatusBadge,
  ManualBadge,
  SeverityBadge,
} from '../components/Badges';
import { Icon } from '../components/Icon';
import { Spinner } from '../components/Spinner';
import {
  ErrorState,
  ForbiddenState,
  StatePanel,
} from '../components/StateViews';
import { useDocumentTitle } from '../hooks/useDocumentTitle';
import {
  formatDateTime,
  formatDateTimeFull,
  formatRelativeTime,
  formatUpdatedAt,
} from '../lib/format';
import {
  ENVIRONMENT_FILTER_OPTIONS,
  ENVIRONMENT_VALUES,
  INCIDENT_STATUS_FILTER_OPTIONS,
  SEVERITY_FILTER_OPTIONS,
  SEVERITY_VALUES,
  environmentDisplay,
  environmentLabel,
  reportStatusMeta,
} from '../lib/labels';

const PAGE_SIZE = 20;

interface Filters {
  status: string;
  severity: string;
  environment: string;
  service: string;
}

const EMPTY_FILTERS: Filters = { status: '', severity: '', environment: '', service: '' };
const ALLOWED_STATUS = new Set(INCIDENT_STATUS_FILTER_OPTIONS.map((option) => option.value));
const ALLOWED_SEVERITY = new Set(SEVERITY_VALUES);
const ALLOWED_ENVIRONMENT = new Set(ENVIRONMENT_VALUES);

function readFilters(params: URLSearchParams): Filters {
  const status = params.get('status')?.trim() ?? '';
  const severity = params.get('severity')?.trim() ?? '';
  const environment = params.get('environment')?.trim() ?? '';
  const service = params.get('service')?.trim() ?? '';
  return {
    status: ALLOWED_STATUS.has(status) ? status : '',
    severity: ALLOWED_SEVERITY.has(severity) ? severity : '',
    environment: ALLOWED_ENVIRONMENT.has(environment) ? environment : '',
    service: service.slice(0, 128),
  };
}

function serializeFilters(filters: Filters): string {
  const params = new URLSearchParams();
  if (filters.status) params.set('status', filters.status);
  if (filters.severity) params.set('severity', filters.severity);
  if (filters.environment) params.set('environment', filters.environment);
  if (filters.service.trim()) params.set('service', filters.service.trim());
  return params.toString();
}

function hasAnyDraft(draft: Filters): boolean {
  return (
    draft.status !== '' ||
    draft.severity !== '' ||
    draft.environment !== '' ||
    draft.service.trim() !== ''
  );
}

function buildListParams(filters: Filters) {
  return {
    limit: PAGE_SIZE,
    status: filters.status || undefined,
    severity: filters.severity || undefined,
    environment: filters.environment || undefined,
    service: filters.service.trim() || undefined,
  };
}

function normalizeItems(raw: unknown): IncidentSummary[] {
  if (!Array.isArray(raw)) return [];
  return raw.filter(
    (item): item is IncidentSummary =>
      typeof item === 'object' &&
      item !== null &&
      typeof (item as { id?: unknown }).id === 'string' &&
      (item as { id: string }).id !== '',
  );
}

function normalizeCursor(raw: unknown): string | null {
  return typeof raw === 'string' && raw.trim() !== '' ? raw : null;
}

function mergeItems(existing: IncidentSummary[], incoming: IncidentSummary[]): IncidentSummary[] {
  const seen = new Set(existing.map((item) => item.id));
  const merged = [...existing];
  for (const item of incoming) {
    if (seen.has(item.id)) continue;
    seen.add(item.id);
    merged.push(item);
  }
  return merged;
}

function reportLabel(value?: string | null): string | null {
  const key = typeof value === 'string' ? value.trim() : '';
  if (!key) return null;
  return reportStatusMeta(key).label;
}

interface IncidentRowProps {
  incident: IncidentSummary;
}

function IncidentRow({ incident }: IncidentRowProps) {
  const title = incident.title?.trim() || '未命名事件';
  const number = incident.incident_number?.trim() || incident.id;
  const service = incident.service?.trim() || '—';
  const environment = incident.environment?.trim() || '';
  const updatedAt = incident.updated_at ?? incident.last_seen_at ?? incident.created_at ?? null;
  const reportText = reportLabel(incident.latest_report_status);
  const alertCount =
    typeof incident.alert_count === 'number' && Number.isFinite(incident.alert_count)
      ? incident.alert_count
      : null;

  return (
    <tr>
      <td className="cell-main" data-label="事件">
        <Link to={`/incidents/${encodeURIComponent(incident.id)}`} className="incident-link">
          <span className="incident-link__title">{title}</span>
          <Icon name="chevron-right" size={16} className="incident-link__arrow" />
        </Link>
        <div className="incident-sub">
          <span className="mono incident-number">{number}</span>
          <ManualBadge isManual={incident.is_manual} />
          {alertCount !== null ? <span className="incident-sub__count">{alertCount} 条告警</span> : null}
        </div>
      </td>
      <td data-label="服务 / 环境">
        <span className="cell-service mono break-all">{service}</span>
        {environment ? (
          <span className="env-tag" title={`环境：${environment}`}>
            {environmentLabel(environment)}
          </span>
        ) : null}
      </td>
      <td data-label="严重级别">
        <SeverityBadge severity={incident.severity} />
      </td>
      <td data-label="状态">
        <IncidentStatusBadge status={incident.status} />
        {reportText ? <span className="cell-sub">报告：{reportText}</span> : null}
      </td>
      <td data-label="最近更新">
        {updatedAt ? (
          <>
            <time dateTime={updatedAt} title={formatDateTimeFull(updatedAt)} className="cell-time">
              {formatDateTime(updatedAt)}
            </time>
            <span className="cell-sub">{formatRelativeTime(updatedAt)}</span>
          </>
        ) : (
          <span className="muted-text">—</span>
        )}
      </td>
    </tr>
  );
}

function ListSkeleton() {
  return (
    <div className="list-skeleton" role="status" aria-live="polite">
      <span className="sr-only">正在加载事件列表…</span>
      {[0, 1, 2, 3, 4].map((index) => (
        <div key={index} className="list-skeleton__row">
          <div className="list-skeleton__main">
            <div className="skeleton skeleton--line skeleton--medium" />
            <div className="skeleton skeleton--line skeleton--tiny" />
          </div>
          <div className="skeleton skeleton--line skeleton--short" />
          <div className="skeleton skeleton--pill" />
          <div className="skeleton skeleton--pill" />
          <div className="skeleton skeleton--line skeleton--short" />
        </div>
      ))}
    </div>
  );
}

/** 事件中心：状态/严重级别/环境/服务筛选（同步 URL）、刷新、游标加载更多与完整状态处理。 */
export function IncidentsPage() {
  useDocumentTitle('事件中心');
  const [searchParams, setSearchParams] = useSearchParams();
  const searchString = searchParams.toString();
  const filters = useMemo(() => readFilters(new URLSearchParams(searchString)), [searchString]);
  const filtersKey = useMemo(() => serializeFilters(filters), [filters]);

  const [draft, setDraft] = useState<Filters>(filters);
  const [items, setItems] = useState<IncidentSummary[]>([]);
  const [nextCursor, setNextCursor] = useState<string | null>(null);
  const [loading, setLoading] = useState(true);
  const [refreshing, setRefreshing] = useState(false);
  const [loadingMore, setLoadingMore] = useState(false);
  const [error, setError] = useState<unknown>(null);
  const [inlineError, setInlineError] = useState<{
    error: unknown;
    source: 'refresh' | 'more';
  } | null>(null);
  const [lastUpdatedAt, setLastUpdatedAt] = useState<number | null>(null);

  const mountedRef = useRef(true);
  const requestSeqRef = useRef(0);
  const abortRef = useRef<AbortController | null>(null);
  const itemsRef = useRef<IncidentSummary[]>([]);
  itemsRef.current = items;

  useEffect(() => {
    mountedRef.current = true;
    return () => {
      mountedRef.current = false;
      abortRef.current?.abort();
      requestSeqRef.current += 1;
    };
  }, []);

  const fetchFirst = useCallback(
    async (nextFilters: Filters, mode: 'initial' | 'refresh'): Promise<void> => {
      const seq = requestSeqRef.current + 1;
      requestSeqRef.current = seq;
      abortRef.current?.abort();
      const controller = new AbortController();
      abortRef.current = controller;

      if (mode === 'initial') {
        setDraft(nextFilters);
        setLoading(true);
        setRefreshing(false);
        setLoadingMore(false);
        setError(null);
        setInlineError(null);
        setItems([]);
        setNextCursor(null);
      } else {
        setRefreshing(true);
        setInlineError(null);
      }

      try {
        const response = await api.listIncidents(buildListParams(nextFilters), controller.signal);
        if (!mountedRef.current || seq !== requestSeqRef.current) return;
        setItems(normalizeItems(response?.items));
        setNextCursor(normalizeCursor(response?.next_cursor));
        setError(null);
        setInlineError(null);
        setLastUpdatedAt(Date.now());
      } catch (fetchError) {
        if (!mountedRef.current || seq !== requestSeqRef.current || isAbortError(fetchError)) return;
        if (mode === 'initial' || itemsRef.current.length === 0) {
          setError(fetchError);
          setItems([]);
          setNextCursor(null);
        } else {
          setInlineError({ error: fetchError, source: 'refresh' });
        }
      } finally {
        if (mountedRef.current && seq === requestSeqRef.current) {
          setLoading(false);
          setRefreshing(false);
        }
      }
    },
    [],
  );

  // 地址栏筛选变化（提交、移除 chip、前进/后退）→ 重置并加载第一页。
  useEffect(() => {
    const parsed = readFilters(new URLSearchParams(searchString));
    void fetchFirst(parsed, 'initial');
  }, [searchString, fetchFirst]);

  const applyFilters = (next: Filters) => {
    const normalized: Filters = {
      status: ALLOWED_STATUS.has(next.status) ? next.status : '',
      severity: ALLOWED_SEVERITY.has(next.severity) ? next.severity : '',
      environment: ALLOWED_ENVIRONMENT.has(next.environment) ? next.environment : '',
      service: next.service.trim().slice(0, 128),
    };
    setDraft(normalized);
    if (serializeFilters(normalized) === filtersKey) {
      if (loading || refreshing || loadingMore) return;
      void fetchFirst(normalized, 'refresh');
      return;
    }
    const params = new URLSearchParams();
    if (normalized.status) params.set('status', normalized.status);
    if (normalized.severity) params.set('severity', normalized.severity);
    if (normalized.environment) params.set('environment', normalized.environment);
    if (normalized.service) params.set('service', normalized.service);
    setSearchParams(params);
  };

  const handleSubmit = (event: FormEvent<HTMLFormElement>) => {
    event.preventDefault();
    applyFilters(draft);
  };

  const handleReset = () => {
    setDraft(EMPTY_FILTERS);
    if (filtersKey !== '') {
      applyFilters(EMPTY_FILTERS);
    } else if (!loading && !refreshing && !loadingMore) {
      void fetchFirst(EMPTY_FILTERS, 'refresh');
    }
  };

  const handleRefresh = () => {
    if (loading || refreshing || loadingMore) return;
    void fetchFirst(filters, 'refresh');
  };

  const handleLoadMore = async () => {
    const cursor = nextCursor;
    if (!cursor || loading || refreshing || loadingMore) return;
    const seq = requestSeqRef.current + 1;
    requestSeqRef.current = seq;
    abortRef.current?.abort();
    const controller = new AbortController();
    abortRef.current = controller;
    setLoadingMore(true);
    setInlineError(null);
    try {
      const response = await api.listIncidents(
        { ...buildListParams(filters), cursor },
        controller.signal,
      );
      if (!mountedRef.current || seq !== requestSeqRef.current) return;
      setItems((previous) => mergeItems(previous, normalizeItems(response?.items)));
      const next = normalizeCursor(response?.next_cursor);
      setNextCursor(next !== null && next !== cursor ? next : null);
      setLastUpdatedAt(Date.now());
      setInlineError(null);
    } catch (fetchError) {
      if (!mountedRef.current || seq !== requestSeqRef.current || isAbortError(fetchError)) return;
      setInlineError({ error: fetchError, source: 'more' });
    } finally {
      if (mountedRef.current && seq === requestSeqRef.current) setLoadingMore(false);
    }
  };

  const retryInline = () => {
    if (!inlineError) return;
    if (inlineError.source === 'more') {
      void handleLoadMore();
    } else {
      void fetchFirst(filters, 'refresh');
    }
  };

  const hasActiveFilters = filtersKey !== '';
  const activeChips = useMemo(() => {
    const chips: Array<{ key: keyof Filters; label: string }> = [];
    if (filters.status) {
      chips.push({
        key: 'status',
        label: `状态：${INCIDENT_STATUS_FILTER_OPTIONS.find((option) => option.value === filters.status)?.label ?? filters.status}`,
      });
    }
    if (filters.severity) {
      chips.push({
        key: 'severity',
        label: `严重级别：${SEVERITY_FILTER_OPTIONS.find((option) => option.value === filters.severity)?.label ?? filters.severity}`,
      });
    }
    if (filters.environment) {
      chips.push({ key: 'environment', label: `环境：${environmentDisplay(filters.environment)}` });
    }
    if (filters.service) {
      chips.push({ key: 'service', label: `服务：${filters.service}` });
    }
    return chips;
  }, [filters]);

  const forbidden = isApiError(error) && error.status === 403;
  const updatedLabel = loading
    ? '正在加载…'
    : refreshing
      ? '正在刷新…'
      : lastUpdatedAt
        ? `更新于 ${formatUpdatedAt(lastUpdatedAt)}`
        : '';
  const resetDisabled = !hasAnyDraft(draft) && !hasActiveFilters;

  return (
    <div className="container page">
      <div className="page-head">
        <div className="page-head__text">
          <p className="eyebrow">INCIDENT CENTER</p>
          <h1 className="page-title">事件中心</h1>
          <p className="page-desc">
            查看并调查正在发生的线上告警。所有结论均来自本轮只读证据，按“已确认 / 高度怀疑 / 证据不足”分级呈现，不提供执行修复或审批入口。
          </p>
        </div>
        <div className="page-head__actions">
          <span className="updated-at" role="status" aria-live="polite">
            {updatedLabel}
          </span>
          <button
            type="button"
            className="btn btn--secondary"
            onClick={handleRefresh}
            disabled={loading || refreshing || loadingMore}
            aria-label="刷新事件列表"
          >
            {refreshing || loading ? <Spinner size="sm" /> : <Icon name="refresh" size={16} />}
            {refreshing ? '刷新中…' : '刷新'}
          </button>
        </div>
      </div>

      <form className="card filters" aria-label="筛选事件" onSubmit={handleSubmit}>
        <div className="filters__grid">
          <div className="field">
            <label className="field__label" htmlFor="filter-status">
              状态
            </label>
            <select
              id="filter-status"
              className="select"
              value={draft.status}
              onChange={(event) => setDraft((prev) => ({ ...prev, status: event.target.value }))}
            >
              <option value="">全部状态</option>
              {INCIDENT_STATUS_FILTER_OPTIONS.map((option) => (
                <option key={option.value} value={option.value}>
                  {option.label}
                </option>
              ))}
            </select>
          </div>
          <div className="field">
            <label className="field__label" htmlFor="filter-severity">
              严重级别
            </label>
            <select
              id="filter-severity"
              className="select"
              value={draft.severity}
              onChange={(event) => setDraft((prev) => ({ ...prev, severity: event.target.value }))}
            >
              <option value="">全部级别</option>
              {SEVERITY_FILTER_OPTIONS.map((option) => (
                <option key={option.value} value={option.value}>
                  {option.label}
                </option>
              ))}
            </select>
          </div>
          <div className="field">
            <label className="field__label" htmlFor="filter-service">
              服务
            </label>
            <input
              id="filter-service"
              name="service"
              type="text"
              className="input"
              value={draft.service}
              maxLength={128}
              placeholder="如 payment-service"
              autoComplete="off"
              spellCheck={false}
              onChange={(event) => setDraft((prev) => ({ ...prev, service: event.target.value }))}
            />
          </div>
          <div className="field">
            <label className="field__label" htmlFor="filter-environment">
              环境
            </label>
            <select
              id="filter-environment"
              className="select"
              value={draft.environment}
              onChange={(event) =>
                setDraft((prev) => ({ ...prev, environment: event.target.value }))
              }
            >
              <option value="">全部环境</option>
              {ENVIRONMENT_FILTER_OPTIONS.map((option) => (
                <option key={option.value} value={option.value}>
                  {option.label}
                </option>
              ))}
            </select>
          </div>
        </div>
        <div className="filters__actions">
          <button type="submit" className="btn btn--primary" disabled={loading && items.length === 0}>
            <Icon name="search" size={16} />
            查询
          </button>
          <button
            type="button"
            className="btn btn--ghost"
            onClick={handleReset}
            disabled={resetDisabled || loading}
          >
            重置
          </button>
          <span className="filters__hint">筛选条件会保存在地址栏，刷新页面或分享链接后可恢复。</span>
        </div>
      </form>

      {activeChips.length > 0 ? (
        <div className="filter-chips" aria-label="当前生效的筛选条件">
          <span className="filter-chips__label">当前筛选</span>
          <ul className="filter-chips__list">
            {activeChips.map((chip) => (
              <li key={chip.key}>
                <button
                  type="button"
                  className="filter-chip"
                  onClick={() => applyFilters({ ...filters, [chip.key]: '' })}
                  aria-label={`移除筛选条件：${chip.label}`}
                >
                  <span>{chip.label}</span>
                  <Icon name="close" size={13} />
                </button>
              </li>
            ))}
          </ul>
          <button
            type="button"
            className="filter-chips__clear"
            onClick={() => applyFilters(EMPTY_FILTERS)}
            disabled={loading}
          >
            清除全部
          </button>
        </div>
      ) : null}

      <section className="list-section" aria-labelledby="incident-list-heading" aria-busy={loading}>
        <h2 id="incident-list-heading" className="sr-only">
          事件列表
        </h2>

        {loading ? (
          <div className="card list-card">
            <ListSkeleton />
          </div>
        ) : error ? (
          forbidden ? (
            <ForbiddenState
              className="state-card"
              title="无权查看事件列表"
              description="当前账号没有查看事件列表所需的权限（incidents:read），或服务端拒绝了本次访问。请确认你使用的账号角色；如权限刚被调整，请退出后重新登录。"
              error={error}
              actions={
                <button
                  type="button"
                  className="btn btn--primary"
                  onClick={() => void fetchFirst(filters, 'initial')}
                >
                  <Icon name="refresh" size={15} />
                  重新加载
                </button>
              }
            />
          ) : (
            <div className="state-card">
              <ErrorState
                title="事件列表加载失败"
                description={<p>没有成功获取事件列表，请稍后重试。如果问题持续存在，请将下方错误码与请求 ID 提供给值班管理员。</p>}
                error={error}
                onRetry={() => void fetchFirst(filters, 'initial')}
              />
            </div>
          )
        ) : (
          <>
            {inlineError ? (
              <Alert
                tone="error"
                title={inlineError.source === 'more' ? '加载更多失败' : '刷新事件列表失败'}
                action={
                  <button type="button" className="btn btn--secondary btn--sm" onClick={retryInline}>
                    重试
                  </button>
                }
              >
                <p>
                  {inlineError.source === 'more'
                    ? '已加载的事件仍可查看；新一页数据没有成功加载。'
                    : '当前显示的是上次成功加载的事件列表，可能不是最新状态。'}
                </p>
                {isApiError(inlineError.error) ? (
                  <p className="alert__trace">
                    错误码 {inlineError.error.code}
                    {inlineError.error.requestId ? ` · 请求 ID ${inlineError.error.requestId}` : ''}
                  </p>
                ) : null}
              </Alert>
            ) : null}

            {items.length === 0 ? (
              hasActiveFilters ? (
                <div className="state-card">
                  <StatePanel
                    tone="empty"
                    icon="search"
                    title="没有符合条件的事件"
                    description={
                      <p>当前筛选条件下没有匹配的事件。可以尝试放宽状态或严重级别，或清除服务、环境限制后重新查询。</p>
                    }
                    actions={
                      <>
                        <button
                          type="button"
                          className="btn btn--primary"
                          onClick={() => applyFilters(EMPTY_FILTERS)}
                        >
                          清除筛选
                        </button>
                        <button
                          type="button"
                          className="btn btn--secondary"
                          onClick={handleRefresh}
                          disabled={refreshing}
                        >
                          <Icon name="refresh" size={15} />
                          刷新列表
                        </button>
                      </>
                    }
                  />
                </div>
              ) : (
                <div className="state-card">
                  <StatePanel
                    tone="empty"
                    icon="inbox"
                    title="还没有事件"
                    description={
                      <p>
                        当告警通过 Webhook 接入，或由响应人创建人工样例后，事件会出现在这里。新事件入队后会自动开始只读调查。
                      </p>
                    }
                    actions={
                      <button
                        type="button"
                        className="btn btn--secondary"
                        onClick={handleRefresh}
                        disabled={refreshing}
                      >
                        <Icon name="refresh" size={15} />
                        刷新列表
                      </button>
                    }
                  />
                </div>
              )
            ) : (
              <div className="card list-card">
                <div className="table-scroll">
                  <table className="incident-table">
                    <caption className="sr-only">
                      事件列表。列包含事件标题与编号、服务与环境、严重级别、调查状态与最近更新；点击事件标题进入详情。
                    </caption>
                    <thead>
                      <tr>
                        <th scope="col">事件</th>
                        <th scope="col">服务 / 环境</th>
                        <th scope="col">严重级别</th>
                        <th scope="col">状态</th>
                        <th scope="col">最近更新</th>
                      </tr>
                    </thead>
                    <tbody>
                      {items.map((incident) => (
                        <IncidentRow key={incident.id} incident={incident} />
                      ))}
                    </tbody>
                  </table>
                </div>
                <div className="list-footer">
                  <p className="list-footer__count">
                    已加载 {items.length} 条{nextCursor ? '' : ' · 已显示全部'}
                  </p>
                  {nextCursor ? (
                    <button
                      type="button"
                      className="btn btn--secondary"
                      onClick={() => {
                        void handleLoadMore();
                      }}
                      disabled={loadingMore || refreshing}
                    >
                      {loadingMore ? <Spinner size="sm" /> : <Icon name="chevron-down" size={16} />}
                      {loadingMore ? '加载中…' : '加载更多'}
                    </button>
                  ) : null}
                </div>
              </div>
            )}
          </>
        )}
      </section>
    </div>
  );
}
