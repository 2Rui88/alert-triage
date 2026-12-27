import { useId, useMemo } from 'react';
import type {
  CausalClaim,
  EvidenceReference,
  Exclusion,
  ReportView as ReportViewModel,
} from '../api/types';
import { formatDateTime, looseText } from '../lib/format';
import { reportStatusMeta } from '../lib/labels';
import { Alert } from './Alert';
import { EvidenceFlags, ReportStatusBadge } from './Badges';
import { Icon, type IconName } from './Icon';

export interface ReportViewProps {
  report: ReportViewModel;
  /** 点击证据引用或证据卡片时打开证据抽屉（由页面发起单独详情请求）。 */
  onOpenEvidence: (evidenceId: string) => void;
}

function isRecord(value: unknown): value is Record<string, unknown> {
  return typeof value === 'object' && value !== null && !Array.isArray(value);
}

function toItems(value: unknown): string[] {
  if (value === null || value === undefined) return [];
  if (Array.isArray(value)) {
    return value.map((item) => looseText(item)).filter((text) => text.trim() !== '');
  }
  const text = looseText(value);
  return text.trim() === '' ? [] : [text];
}

function extractEvidenceIds(item: unknown): string[] {
  if (!isRecord(item)) return [];
  const raw = item.evidence_ids ?? item.evidenceIds;
  if (Array.isArray(raw)) {
    return raw
      .map((entry) => (typeof entry === 'string' ? entry.trim() : looseText(entry).trim()))
      .filter((entry) => entry !== '');
  }
  if (typeof raw === 'string' && raw.trim() !== '') return [raw.trim()];
  return [];
}

function normalizeClaim(item: unknown): { text: string; evidenceIds: string[] } {
  if (typeof item === 'string') return { text: item, evidenceIds: [] };
  if (isRecord(item)) {
    const claim = (item as CausalClaim).claim;
    const text = typeof claim === 'string' ? claim : looseText(claim ?? item);
    return { text, evidenceIds: extractEvidenceIds(item) };
  }
  return { text: looseText(item), evidenceIds: [] };
}

function normalizeExclusion(item: unknown): {
  candidate: string;
  reason: string;
  evidenceIds: string[];
} {
  if (typeof item === 'string') return { candidate: item, reason: '', evidenceIds: [] };
  if (isRecord(item)) {
    const exclusion = item as Exclusion;
    const candidate = typeof exclusion.candidate === 'string' ? exclusion.candidate : '';
    const reason = typeof exclusion.reason === 'string' ? exclusion.reason : '';
    return {
      candidate: candidate || looseText(item),
      reason,
      evidenceIds: extractEvidenceIds(item),
    };
  }
  return { candidate: looseText(item), reason: '', evidenceIds: [] };
}

function normalizeEvidenceRefs(value: unknown): EvidenceReference[] {
  if (!Array.isArray(value)) return [];
  const seen = new Set<string>();
  const refs: EvidenceReference[] = [];
  for (const raw of value) {
    if (!isRecord(raw)) continue;
    const id = typeof raw.evidence_id === 'string' ? raw.evidence_id.trim() : '';
    if (id === '' || seen.has(id)) continue;
    seen.add(id);
    refs.push(raw as unknown as EvidenceReference);
  }
  return refs;
}

const VERDICT_ICONS: Record<string, IconName> = {
  confirmed: 'check-circle',
  highly_suspected: 'alert-triangle',
  insufficient_evidence: 'help-circle',
};

function EvidenceChip({
  evidenceId,
  reference,
  onOpen,
}: {
  evidenceId: string;
  reference?: EvidenceReference;
  onOpen: (evidenceId: string) => void;
}) {
  const shortId = evidenceId.length > 18 ? `${evidenceId.slice(0, 14)}…` : evidenceId;
  const name = reference?.tool_name?.trim() || reference?.source_system?.trim() || '';
  return (
    <button
      type="button"
      className="evidence-chip"
      onClick={() => onOpen(evidenceId)}
      title={`查看证据 ${evidenceId}`}
      aria-label={`查看证据${name ? `：${name}` : ''}（${evidenceId}）`}
    >
      <Icon name="file-text" size={13} />
      <span className="mono">{name || shortId}</span>
      {name ? <span className="evidence-chip__id mono">{shortId}</span> : null}
    </button>
  );
}

/**
 * 诊断报告（纯展示）：区分 confirmed / highly_suspected / insufficient_evidence，
 * 展示因果链、排除项、未确认点、下一步、局限、引用证据、校验与生成信息。
 * 所有模型/工具文本均通过 React 文本节点渲染（无 dangerouslySetInnerHTML）。
 */
export function ReportView({ report, onOpenEvidence }: ReportViewProps) {
  const uid = useId();
  const headingId = `${uid}-report-heading`;
  const statusMeta = reportStatusMeta(report.status);
  const verdictIcon = VERDICT_ICONS[report.status ?? ''] ?? 'help-circle';

  const evidenceRefs = useMemo(() => normalizeEvidenceRefs(report.evidence_refs), [report.evidence_refs]);
  const evidenceMap = useMemo(() => {
    const map = new Map<string, EvidenceReference>();
    for (const ref of evidenceRefs) map.set(ref.evidence_id, ref);
    return map;
  }, [evidenceRefs]);

  const chain = useMemo(() => {
    if (!Array.isArray(report.causal_chain)) return [];
    return report.causal_chain.map((item) => normalizeClaim(item));
  }, [report.causal_chain]);
  const exclusions = useMemo(() => {
    if (!Array.isArray(report.exclusions)) return [];
    return report.exclusions.map((item) => normalizeExclusion(item));
  }, [report.exclusions]);
  const unconfirmed = useMemo(() => toItems(report.unconfirmed), [report.unconfirmed]);
  const nextSteps = useMemo(() => toItems(report.next_steps), [report.next_steps]);
  const limitations = useMemo(() => toItems(report.limitations), [report.limitations]);
  const warnings = useMemo(() => toItems(report.validator?.warnings), [report.validator]);

  const summaryText = report.summary?.trim() ?? '';
  const conclusionText = report.conclusion?.trim() ?? '';
  const hasSimulatedOrStale = evidenceRefs.some((ref) => ref.is_simulated === true || ref.is_stale === true);
  const validator = report.validator ?? null;
  const generatedBy = report.generated_by ?? null;
  const evidenceCountLabel = evidenceRefs.length > 0 ? `（${evidenceRefs.length}）` : '';

  return (
    <article className="card report-card" aria-labelledby={headingId}>
      <header className="report-head">
        <div className="report-head__main">
          <p className="eyebrow">DIAGNOSIS REPORT</p>
          <div className="report-head__title-row">
            <h2 id={headingId} className="card__title report-head__title">
              <Icon name="file-text" size={19} />
              诊断报告
            </h2>
            <ReportStatusBadge status={report.status} size="lg" />
          </div>
          <p className="report-head__meta">
            <span>
              报告 ID <code className="mono break-all">{report.id || '—'}</code>
            </span>
            {report.created_at ? (
              <span>
                生成于{' '}
                <time dateTime={report.created_at}>{formatDateTime(report.created_at)}</time>
              </span>
            ) : null}
          </p>
        </div>
      </header>

      <div className={`report-verdict report-verdict--${statusMeta.tone}`}>
        <span className="report-verdict__icon" aria-hidden="true">
          <Icon name={verdictIcon} size={22} />
        </span>
        <div>
          <p className="report-verdict__label">结论分级：{statusMeta.label}</p>
          <p className="report-verdict__desc">{statusMeta.description}</p>
        </div>
      </div>

      {hasSimulatedOrStale ? (
        <Alert tone="warning" title="证据来源限制">
          <p>
            本报告引用了模拟 / 夹具证据或陈旧缓存证据。按报告校验规则，此类报告不得标记为“已确认”；请结合下方局限说明与人工判断解读。
          </p>
        </Alert>
      ) : null}

      <section className="report-block" aria-labelledby={`${uid}-summary`}>
        <h3 id={`${uid}-summary`} className="report-block__title">
          摘要
        </h3>
        {summaryText ? (
          <p className="report-lead">{summaryText}</p>
        ) : (
          <p className="muted-text">报告未提供摘要。</p>
        )}
      </section>

      <section className="report-block report-conclusion" aria-labelledby={`${uid}-conclusion`}>
        <h3 id={`${uid}-conclusion`} className="report-block__title">
          结论
        </h3>
        {conclusionText ? (
          <p className="report-conclusion__text">{conclusionText}</p>
        ) : (
          <p className="muted-text">报告未提供结论文本。</p>
        )}
      </section>

      <section className="report-block" aria-labelledby={`${uid}-chain`}>
        <h3 id={`${uid}-chain`} className="report-block__title">
          因果链
          {chain.length > 0 ? <span className="count-pill">{chain.length}</span> : null}
        </h3>
        {chain.length === 0 ? (
          <p className="muted-text">报告未列出因果链。</p>
        ) : (
          <ol className="causal-list">
            {chain.map((item, index) => (
              <li key={index} className="causal-item">
                <span className="causal-item__index" aria-hidden="true">
                  {String(index + 1).padStart(2, '0')}
                </span>
                <div className="causal-item__body">
                  <p className="causal-item__claim">{item.text || '（未提供断言文本）'}</p>
                  {item.evidenceIds.length > 0 ? (
                    <div className="evidence-chips">
                      <span className="evidence-chips__label">引用证据</span>
                      {item.evidenceIds.map((id) => (
                        <EvidenceChip
                          key={id}
                          evidenceId={id}
                          reference={evidenceMap.get(id)}
                          onOpen={onOpenEvidence}
                        />
                      ))}
                    </div>
                  ) : (
                    <p className="evidence-chips__empty">该断言未引用证据</p>
                  )}
                </div>
              </li>
            ))}
          </ol>
        )}
      </section>

      <section className="report-block" aria-labelledby={`${uid}-exclusions`}>
        <h3 id={`${uid}-exclusions`} className="report-block__title">
          排除项
          {exclusions.length > 0 ? <span className="count-pill">{exclusions.length}</span> : null}
        </h3>
        {exclusions.length === 0 ? (
          <p className="muted-text">报告未列出排除项。</p>
        ) : (
          <ul className="exclusion-list">
            {exclusions.map((item, index) => (
              <li key={index} className="exclusion-item">
                <div className="exclusion-item__head">
                  <span className="exclusion-item__icon" aria-hidden="true">
                    <Icon name="close" size={14} strokeWidth={2.2} />
                  </span>
                  <p className="exclusion-item__candidate">
                    <span className="sr-only">已排除：</span>
                    {item.candidate || '（未命名候选原因）'}
                  </p>
                </div>
                {item.reason ? <p className="exclusion-item__reason">{item.reason}</p> : null}
                {item.evidenceIds.length > 0 ? (
                  <div className="evidence-chips">
                    <span className="evidence-chips__label">依据证据</span>
                    {item.evidenceIds.map((id) => (
                      <EvidenceChip
                        key={id}
                        evidenceId={id}
                        reference={evidenceMap.get(id)}
                        onOpen={onOpenEvidence}
                      />
                    ))}
                  </div>
                ) : null}
              </li>
            ))}
          </ul>
        )}
      </section>

      <section className="report-block" aria-labelledby={`${uid}-unconfirmed`}>
        <h3 id={`${uid}-unconfirmed`} className="report-block__title">
          未确认点
          {unconfirmed.length > 0 ? <span className="count-pill count-pill--warn">{unconfirmed.length}</span> : null}
        </h3>
        {unconfirmed.length === 0 ? (
          <p className="muted-text">报告未列出未确认点。</p>
        ) : (
          <ul className="bullet-list bullet-list--warn">
            {unconfirmed.map((text, index) => (
              <li key={index}>
                <Icon name="help-circle" size={16} />
                <span className="break-word">{text}</span>
              </li>
            ))}
          </ul>
        )}
      </section>

      <section className="report-block" aria-labelledby={`${uid}-next`}>
        <h3 id={`${uid}-next`} className="report-block__title">
          下一步建议
          {nextSteps.length > 0 ? <span className="count-pill">{nextSteps.length}</span> : null}
        </h3>
        {nextSteps.length === 0 ? (
          <p className="muted-text">报告未给出下一步建议。</p>
        ) : (
          <ol className="step-list">
            {nextSteps.map((text, index) => (
              <li key={index}>
                <span className="step-list__num" aria-hidden="true">
                  {index + 1}
                </span>
                <span className="break-word">{text}</span>
              </li>
            ))}
          </ol>
        )}
        <p className="report-readonly-note">
          <Icon name="shield" size={14} />
          以上为只读分析建议，工作台不会执行任何步骤；如需变更，请遵循你所在团队的变更与审批流程。
        </p>
      </section>

      <section className="report-block" aria-labelledby={`${uid}-limitations`}>
        <h3 id={`${uid}-limitations`} className="report-block__title">
          局限说明
          {limitations.length > 0 ? <span className="count-pill">{limitations.length}</span> : null}
        </h3>
        {limitations.length === 0 ? (
          <p className="muted-text">报告未附加局限说明。</p>
        ) : (
          <ul className="limitation-list">
            {limitations.map((text, index) => (
              <li key={index}>
                <Icon name="info" size={15} />
                <span className="break-word">{text}</span>
              </li>
            ))}
          </ul>
        )}
      </section>

      <section className="report-block" aria-labelledby={`${uid}-evidence`}>
        <h3 id={`${uid}-evidence`} className="report-block__title">
          引用证据{evidenceCountLabel}
        </h3>
        {evidenceRefs.length === 0 ? (
          <p className="muted-text">
            报告未附带证据引用
            {report.status === 'insufficient_evidence' ? '（证据不足时可能没有可引用的证据）。' : '。'}
          </p>
        ) : (
          <ul className="evidence-refs">
            {evidenceRefs.map((ref) => {
              const tool = ref.tool_name?.trim() || ref.source_system?.trim() || '证据';
              const source = ref.source_system?.trim() || '';
              return (
                <li key={ref.evidence_id}>
                  <button
                    type="button"
                    className="evidence-ref"
                    onClick={() => onOpenEvidence(ref.evidence_id)}
                    aria-label={`查看证据详情：${tool}（${ref.evidence_id}）`}
                  >
                    <span className="evidence-ref__icon" aria-hidden="true">
                      <Icon name="file-text" size={18} />
                    </span>
                    <span className="evidence-ref__main">
                      <span className="evidence-ref__top">
                        <span className="evidence-ref__title">{tool}</span>
                        {source && source !== tool ? (
                          <span className="evidence-ref__source">来源：{source}</span>
                        ) : null}
                      </span>
                      {ref.excerpt ? (
                        <span className="evidence-ref__excerpt">{ref.excerpt}</span>
                      ) : (
                        <span className="evidence-ref__excerpt muted-text">（无摘录）</span>
                      )}
                      <span className="evidence-ref__meta">
                        {ref.resource ? (
                          <span className="mono break-all">资源 {ref.resource}</span>
                        ) : null}
                        {ref.version ? <span>版本 {ref.version}</span> : null}
                        {ref.observed_at ? (
                          <span>
                            观察于{' '}
                            <time dateTime={ref.observed_at}>{formatDateTime(ref.observed_at)}</time>
                          </span>
                        ) : null}
                        <span className="mono evidence-ref__id">ID {ref.evidence_id}</span>
                      </span>
                      <EvidenceFlags reference={ref} />
                    </span>
                    <span className="evidence-ref__cta" aria-hidden="true">
                      <Icon name="chevron-right" size={18} />
                    </span>
                  </button>
                </li>
              );
            })}
          </ul>
        )}
      </section>

      <footer className="report-footer">
        <div className="report-footer__col">
          <h3 className="report-footer__title">报告校验</h3>
          {validator ? (
            <>
              <p className="report-footer__meta">
                校验器版本 <code className="mono">{validator.version || '—'}</code>
              </p>
              {warnings.length > 0 ? (
                <div className="report-warnings">
                  <p className="report-warnings__title">
                    <Icon name="alert-triangle" size={15} />
                    校验警告（{warnings.length}）
                  </p>
                  <ul>
                    {warnings.map((warning, index) => (
                      <li key={index}>{warning}</li>
                    ))}
                  </ul>
                </div>
              ) : (
                <p className="report-validator-ok">
                  <Icon name="check-circle" size={15} />
                  校验器未报告警告
                </p>
              )}
            </>
          ) : (
            <p className="muted-text">报告未附带校验器信息。</p>
          )}
        </div>
        <div className="report-footer__col">
          <h3 className="report-footer__title">生成信息</h3>
          <dl className="meta-list meta-list--compact">
            <div className="meta-list__row">
              <dt>模型</dt>
              <dd className="mono break-all">{generatedBy?.model?.trim() || '—'}</dd>
            </div>
            <div className="meta-list__row">
              <dt>提示词版本</dt>
              <dd className="mono break-all">{generatedBy?.prompt_version?.trim() || '—'}</dd>
            </div>
            <div className="meta-list__row">
              <dt>运行 ID</dt>
              <dd className="mono break-all">{report.run_id || '—'}</dd>
            </div>
          </dl>
        </div>
      </footer>
    </article>
  );
}
