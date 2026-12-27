import { useEffect, useMemo, useState } from 'react';
import * as api from '../api/endpoints';
import { isAbortError, isApiError } from '../api/http';
import type { EvidenceDetail, EvidenceReference } from '../api/types';
import { formatDateTime } from '../lib/format';
import { looseText, prettyJson } from '../lib/format';
import { Alert } from './Alert';
import { EvidenceFlags } from './Badges';
import { CopyButton } from './CopyButton';
import { Drawer } from './Drawer';
import { InlineLoader } from './StateViews';
import { StatePanel } from './StateViews';

const TITLE_ID = 'evidence-drawer-title';

export interface EvidenceDrawerProps {
  incidentId: string;
  evidenceId: string;
  reference?: EvidenceReference | null;
  onClose: () => void;
  /** 允许测试注入；生产使用真实 API。 */
  loadEvidence?: (
    incidentId: string,
    evidenceId: string,
    signal?: AbortSignal,
  ) => Promise<EvidenceDetail>;
}

function isRecord(value: unknown): value is Record<string, unknown> {
  return typeof value === 'object' && value !== null && !Array.isArray(value);
}

function hasStructuredContent(value: unknown): boolean {
  if (value === null || value === undefined) return false;
  if (typeof value === 'string') return value.trim() !== '';
  if (Array.isArray(value)) return value.length > 0;
  if (isRecord(value)) return Object.keys(value).length > 0;
  return true;
}

function formatClassification(value: unknown): string {
  if (typeof value === 'string') {
    const map: Record<string, string> = {
      public: '公开（public）',
      internal: '内部（internal）',
      confidential: '机密（confidential）',
      restricted: '受限（restricted）',
    };
    return map[value] ?? value;
  }
  return looseText(value) || '—';
}

export function EvidenceDrawer({
  incidentId,
  evidenceId,
  reference,
  onClose,
  loadEvidence,
}: EvidenceDrawerProps) {
  const loader = loadEvidence ?? api.getEvidence;
  const [data, setData] = useState<EvidenceDetail | null>(null);
  const [loading, setLoading] = useState(true);
  const [error, setError] = useState<unknown>(null);
  const [reloadNonce, setReloadNonce] = useState(0);

  useEffect(() => {
    const controller = new AbortController();
    let cancelled = false;
    setLoading(true);
    setError(null);
    setData(null);
    loader(incidentId, evidenceId, controller.signal)
      .then((result) => {
        if (cancelled) return;
        setData(result);
      })
      .catch((loadError: unknown) => {
        if (cancelled || isAbortError(loadError)) return;
        setError(loadError);
      })
      .finally(() => {
        if (!cancelled) setLoading(false);
      });
    return () => {
      cancelled = true;
      controller.abort();
    };
  }, [incidentId, evidenceId, loader, reloadNonce]);

  const contentText = useMemo(() => {
    if (!data) return '';
    return typeof data.content === 'string' ? data.content : prettyJson(data.content);
  }, [data]);

  const queryText = useMemo(() => {
    if (!data || !hasStructuredContent(data.query)) return '';
    return prettyJson(data.query);
  }, [data]);

  const metadataText = useMemo(() => {
    if (!data || !hasStructuredContent(data.metadata)) return '';
    return prettyJson(data.metadata);
  }, [data]);

  const header = (
    <div>
      <p className="eyebrow">EVIDENCE · 只读证据</p>
      <h2 id={TITLE_ID} className="dialog__title">
        {data?.tool_name ?? reference?.tool_name ?? '证据详情'}
      </h2>
      <p className="dialog__subtitle mono break-all">{evidenceId}</p>
    </div>
  );

  return (
    <Drawer
      titleId={TITLE_ID}
      onClose={onClose}
      header={header}
      size="lg"
      className="drawer--evidence"
      closeLabel="关闭证据详情"
    >
      {loading ? (
        <div className="drawer-loading" role="status" aria-live="polite">
          <InlineLoader label="正在加载证据内容…" />
          <div className="skeleton skeleton--line" />
          <div className="skeleton skeleton--line skeleton--short" />
          <div className="skeleton skeleton--block" />
        </div>
      ) : error ? (
        <div className="drawer-error">
          {isApiError(error) && error.status === 403 ? (
            <StatePanel
              tone="forbidden"
              icon="lock"
              title="无权查看该证据"
              description={
                <p>该证据可能属于你无权访问的服务范围，或当前账号缺少读取权限。证据内容不会在列表或摘要中泄露。</p>
              }
              details={
                <p className="state-meta">
                  错误码 {error.code}
                  {error.requestId ? ` · 请求 ID ${error.requestId}` : ''}
                </p>
              }
              actions={
                <button type="button" className="btn btn--secondary" onClick={onClose}>
                  关闭
                </button>
              }
            />
          ) : isApiError(error) && error.status === 404 ? (
            <StatePanel
              tone="notfound"
              icon="search"
              title="未找到该证据"
              description={
                <p>该证据不存在，或不属于当前事件与本轮调查。请刷新事件后重新打开证据引用。</p>
              }
              details={
                <p className="state-meta">
                  错误码 {error.code}
                  {error.requestId ? ` · 请求 ID ${error.requestId}` : ''}
                </p>
              }
              actions={
                <button type="button" className="btn btn--secondary" onClick={onClose}>
                  关闭
                </button>
              }
            />
          ) : (
            <StatePanel
              tone="error"
              icon="alert-triangle"
              title="证据加载失败"
              description={<p>没有成功获取证据详情，请稍后重试。已展示的报告内容不受影响。</p>}
              details={
                <p className="state-meta">
                  {isApiError(error) ? error.message : '请求未成功完成，请稍后重试。'}
                  {isApiError(error) && error.requestId ? ` · 请求 ID ${error.requestId}` : ''}
                </p>
              }
              actions={
                <>
                  <button
                    type="button"
                    className="btn btn--primary"
                    onClick={() => setReloadNonce((value) => value + 1)}
                  >
                    重试
                  </button>
                  <button type="button" className="btn btn--secondary" onClick={onClose}>
                    关闭
                  </button>
                </>
              }
            />
          )}
        </div>
      ) : data ? (
        <div className="evidence-detail">
          <EvidenceFlags reference={data} />
          {data.is_simulated ? (
            <Alert tone="warning" title="模拟 / 夹具证据">
              <p>
                该证据来自模拟或夹具数据，仅用于开发验证。引用它的报告不得标记为“已确认”，请勿据此推断真实线上状态。
              </p>
            </Alert>
          ) : null}
          {data.is_stale || data.degraded ? (
            <Alert tone="warning" title="证据时效或完整性受限">
              <p>
                {data.is_stale ? '该证据来自陈旧缓存，可能无法反映当前状态。' : ''}
                {data.degraded ? '工具在降级状态下返回了该证据，结果可能不完整。' : ''}
                请结合观察时间与限制说明判断。
              </p>
            </Alert>
          ) : null}

          <dl className="meta-grid evidence-meta">
            <div className="meta-grid__item">
              <dt>来源系统</dt>
              <dd>{data.source_system?.trim() || '—'}</dd>
            </div>
            <div className="meta-grid__item">
              <dt>工具</dt>
              <dd className="mono">{data.tool_name?.trim() || '—'}</dd>
            </div>
            <div className="meta-grid__item meta-grid__item--wide">
              <dt>资源</dt>
              <dd className="break-all">{data.resource?.trim() || '—'}</dd>
            </div>
            <div className="meta-grid__item">
              <dt>版本</dt>
              <dd className="mono break-all">{data.version ?? data.resource_version ?? '—'}</dd>
            </div>
            <div className="meta-grid__item">
              <dt>观察时间</dt>
              <dd>
                {data.observed_at ? (
                  <time dateTime={data.observed_at}>{formatDateTime(data.observed_at)}</time>
                ) : (
                  '—'
                )}
              </dd>
            </div>
            <div className="meta-grid__item">
              <dt>分类</dt>
              <dd>{formatClassification(data.classification)}</dd>
            </div>
            {data.service || data.environment ? (
              <div className="meta-grid__item">
                <dt>服务 / 环境</dt>
                <dd>
                  {[data.service, data.environment].filter(Boolean).join(' · ') || '—'}
                </dd>
              </div>
            ) : null}
            <div className="meta-grid__item meta-grid__item--wide">
              <dt>内容哈希</dt>
              <dd className="hash-row">
                <code className="mono break-all">{data.content_hash?.trim() || '—'}</code>
                {data.content_hash ? <CopyButton text={data.content_hash} label="复制哈希" /> : null}
              </dd>
            </div>
          </dl>

          <section className="evidence-section" aria-labelledby="evidence-query-heading">
            <div className="evidence-section__head">
              <h3 id="evidence-query-heading" className="evidence-section__title">
                查询条件
              </h3>
            </div>
            {queryText ? (
              <pre className="code-block" tabIndex={0} aria-label="证据查询条件">
                {queryText}
              </pre>
            ) : (
              <p className="muted-text">未记录查询条件。</p>
            )}
          </section>

          <section className="evidence-section" aria-labelledby="evidence-content-heading">
            <div className="evidence-section__head">
              <h3 id="evidence-content-heading" className="evidence-section__title">
                证据内容
              </h3>
              {contentText ? <CopyButton text={contentText} label="复制内容" /> : null}
            </div>
            {contentText ? (
              <pre className="evidence-content" tabIndex={0} aria-label="证据原文（纯文本）">
                {contentText}
              </pre>
            ) : (
              <p className="muted-text">证据内容为空。</p>
            )}
          </section>

          {metadataText ? (
            <section className="evidence-section" aria-labelledby="evidence-metadata-heading">
              <div className="evidence-section__head">
                <h3 id="evidence-metadata-heading" className="evidence-section__title">
                  元数据
                </h3>
              </div>
              <pre className="code-block" tabIndex={0} aria-label="证据元数据">
                {metadataText}
              </pre>
            </section>
          ) : null}

          <p className="evidence-footnote">
            <span aria-hidden="true">ⓘ </span>
            证据为只读、脱敏后的结果副本。内容可能包含不可信文本，工作台仅以纯文本展示，不会执行其中的任何指令。
          </p>
        </div>
      ) : null}
    </Drawer>
  );
}
