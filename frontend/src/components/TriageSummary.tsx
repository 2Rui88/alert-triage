import {
  complexityLabel,
  requestTypeLabel,
  riskLabel,
} from '../lib/labels';
import { buildTriageSummary } from '../lib/triage';
import { Alert } from './Alert';
import { Badge } from './Badges';
import { Icon } from './Icon';

export interface TriageSummaryProps {
  triage: unknown;
  headingId?: string;
}

/**
 * 分诊摘要：展示规则/分类器产出的请求类型、复杂度、风险、场景、依据与命中规则。
 * 完全只读；不提供任何审批或执行入口。未知/扩展字段收在“原始分诊决策”折叠区中。
 */
export function TriageSummary({ triage, headingId = 'triage-heading' }: TriageSummaryProps) {
  const model = buildTriageSummary(triage);
  const hasCurated = Boolean(
    model.requestType ||
      model.complexity ||
      model.risk ||
      model.scenario ||
      model.confidence ||
      model.reasons.length > 0 ||
      model.matchedRules.length > 0,
  );

  return (
    <section className="card triage-card" aria-labelledby={headingId}>
      <header className="card__head">
        <div>
          <p className="eyebrow">TRIAGE</p>
          <h2 id={headingId} className="card__title">
            <Icon name="activity" size={17} />
            分诊摘要
          </h2>
        </div>
        {!model.isEmpty && model.classifierUsed ? (
          <Badge tone="info" className="badge--sm" title="规则优先，分类器参与了分诊或提升判定">
            规则 + 分类器
          </Badge>
        ) : null}
      </header>

      {model.isEmpty ? (
        <p className="muted-text">
          当前尚无分诊结果。分诊完成后，会在此展示请求类型、复杂度、风险等级与命中规则。
        </p>
      ) : (
        <div className="triage-body">
          {model.classifierDegraded ? (
            <Alert tone="warning" title="分类器已降级">
              <p>分类器不可用或输出无法解析，分诊已按保守策略回退；请结合报告限制说明解读结论。</p>
            </Alert>
          ) : null}

          {hasCurated ? (
            <dl className="triage-list">
              {model.requestType ? (
                <div className="triage-list__row">
                  <dt>请求类型</dt>
                  <dd>{requestTypeLabel(model.requestType)}</dd>
                </div>
              ) : null}
              {model.complexity ? (
                <div className="triage-list__row">
                  <dt>复杂度</dt>
                  <dd>{complexityLabel(model.complexity)}</dd>
                </div>
              ) : null}
              {model.risk ? (
                <div className="triage-list__row">
                  <dt>风险等级</dt>
                  <dd>{riskLabel(model.risk)}</dd>
                </div>
              ) : null}
              {model.scenario ? (
                <div className="triage-list__row">
                  <dt>命中场景</dt>
                  <dd className="break-all">{model.scenario}</dd>
                </div>
              ) : null}
              {model.confidence ? (
                <div className="triage-list__row">
                  <dt>置信度</dt>
                  <dd>{model.confidence}</dd>
                </div>
              ) : null}
            </dl>
          ) : (
            <p className="muted-text">分诊字段格式未识别，已保留原始决策，可在下方展开核对。</p>
          )}

          {model.requiresClarification || model.writeIntent ? (
            <div className="flag-row">
              {model.requiresClarification ? (
                <Badge tone="purple" icon="help-circle" className="badge--sm">
                  需要补充信息
                </Badge>
              ) : null}
              {model.writeIntent ? (
                <Badge tone="warning" icon="shield" className="badge--sm">
                  含写意图 · 仅只读分析
                </Badge>
              ) : null}
            </div>
          ) : null}

          {model.matchedRules.length > 0 ? (
            <div className="triage-block">
              <h3 className="triage-block__title">命中规则</h3>
              <ul className="chip-list" aria-label="命中的分诊规则">
                {model.matchedRules.map((rule, index) => (
                  <li key={`${rule}-${index}`} className="chip chip--mono">
                    {rule}
                  </li>
                ))}
              </ul>
            </div>
          ) : null}

          {model.reasons.length > 0 ? (
            <div className="triage-block">
              <h3 className="triage-block__title">分诊依据</h3>
              <ul className="plain-list">
                {model.reasons.map((reason, index) => (
                  <li key={index}>{reason}</li>
                ))}
              </ul>
            </div>
          ) : null}

          <p className="triage-note">
            <Icon name="shield" size={14} />
            分诊只决定调查复杂度、风险下限与可用只读工具；阶段 1 不执行任何变更。
          </p>

          {model.raw ? (
            <details className="raw-details">
              <summary>查看原始分诊决策</summary>
              <pre className="code-block" tabIndex={0} aria-label="原始分诊决策（纯文本）">
                {model.raw}
              </pre>
            </details>
          ) : null}
        </div>
      )}
    </section>
  );
}
