import type { ReactNode } from 'react';
import type { EvidenceReference } from '../api/types';
import {
  incidentStatusMeta,
  reportStatusMeta,
  severityMeta,
  workflowStatusMeta,
  type Tone,
} from '../lib/labels';
import { Icon, type IconName } from './Icon';

export interface BadgeProps {
  tone: Tone;
  children: ReactNode;
  icon?: IconName;
  dot?: boolean;
  className?: string;
  title?: string;
}

export function Badge({ tone, children, icon, dot = false, className, title }: BadgeProps) {
  const classes = ['badge', `badge--${tone}`, className].filter(Boolean).join(' ');
  return (
    <span className={classes} title={title}>
      {icon ? <Icon name={icon} size={13} strokeWidth={2} /> : null}
      {dot ? <span className="badge__dot" aria-hidden="true" /> : null}
      <span>{children}</span>
    </span>
  );
}

export function SeverityBadge({ severity }: { severity?: string | null }) {
  const meta = severityMeta(severity);
  return (
    <Badge tone={meta.tone} dot title={`严重级别：${meta.label}`}>
      {meta.label}
    </Badge>
  );
}

export function IncidentStatusBadge({ status }: { status?: string | null }) {
  const meta = incidentStatusMeta(status);
  return (
    <Badge tone={meta.tone} dot title={`事件状态：${meta.label}`}>
      {meta.label}
    </Badge>
  );
}

export function WorkflowStatusBadge({ status }: { status?: string | null }) {
  const meta = workflowStatusMeta(status);
  return (
    <Badge tone={meta.tone} dot title={`调查状态：${meta.label}`}>
      {meta.label}
    </Badge>
  );
}

const REPORT_STATUS_ICONS: Record<string, IconName> = {
  confirmed: 'check-circle',
  highly_suspected: 'alert-triangle',
  insufficient_evidence: 'help-circle',
};

export function ReportStatusBadge({
  status,
  size = 'md',
}: {
  status?: string | null;
  size?: 'md' | 'lg';
}) {
  const meta = reportStatusMeta(status);
  const icon = REPORT_STATUS_ICONS[status ?? ''] ?? 'help-circle';
  return (
    <Badge
      tone={meta.tone}
      icon={icon}
      className={size === 'lg' ? 'badge--lg' : undefined}
      title={meta.description}
    >
      {meta.label}
    </Badge>
  );
}

/** 人工样例标记：与真实告警区分展示。 */
export function ManualBadge({ isManual }: { isManual?: boolean | null }) {
  if (!isManual) return null;
  return (
    <Badge tone="purple" title="该事件由人工创建，属于样例数据，不代表真实线上告警。" className="badge--sm">
      人工样例
    </Badge>
  );
}

const EVIDENCE_FLAG_META: ReadonlyArray<{
  key: keyof Pick<EvidenceReference, 'is_simulated' | 'is_stale' | 'degraded' | 'is_cached'>;
  label: string;
  tone: Tone;
  icon: IconName;
  title: string;
}> = [
  {
    key: 'is_simulated',
    label: '模拟 / 夹具证据',
    tone: 'purple',
    icon: 'alert-triangle',
    title: '该证据来自模拟或夹具数据，属于开发验证材料；引用它的报告不得标记为“已确认”。',
  },
  {
    key: 'is_stale',
    label: '陈旧缓存',
    tone: 'warning',
    icon: 'clock',
    title: '该证据来自过期的缓存结果，可能无法反映当前状态。',
  },
  {
    key: 'degraded',
    label: '降级结果',
    tone: 'warning',
    icon: 'alert-triangle',
    title: '工具在降级状态下返回了该证据，完整性或时效性可能受限。',
  },
  {
    key: 'is_cached',
    label: '缓存命中',
    tone: 'info',
    icon: 'clock',
    title: '该证据来自只读工具缓存；缓存结果同样经过权限与范围校验。',
  },
];

// eslint-disable-next-line react-refresh/only-export-components -- 与徽章共用同一份证据标记定义。
export function hasEvidenceFlags(reference?: EvidenceReference | null): boolean {
  if (!reference) return false;
  return EVIDENCE_FLAG_META.some((flag) => reference[flag.key] === true);
}

export function EvidenceFlags({
  reference,
  className,
}: {
  reference?: EvidenceReference | null;
  className?: string;
}) {
  if (!reference) return null;
  const active = EVIDENCE_FLAG_META.filter((flag) => reference[flag.key] === true);
  if (active.length === 0) return null;
  return (
    <span className={['flag-row', className].filter(Boolean).join(' ')}>
      {active.map((flag) => (
        <Badge key={flag.key} tone={flag.tone} icon={flag.icon} title={flag.title} className="badge--sm">
          {flag.label}
        </Badge>
      ))}
    </span>
  );
}
