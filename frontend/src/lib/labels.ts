import { safeNextPath, DEFAULT_NEXT_PATH } from './safeNext';

export type Tone = 'success' | 'warning' | 'danger' | 'high' | 'info' | 'active' | 'neutral' | 'purple';

export interface BadgeMeta {
  label: string;
  tone: Tone;
  description?: string;
}

/* ------------------------------------------------------------------ */
/* 事件 & 运行状态                                                     */
/* ------------------------------------------------------------------ */

const INCIDENT_STATUS_META: Record<string, BadgeMeta> = {
  open: { label: '待调查', tone: 'info' },
  investigating: { label: '调查中', tone: 'active' },
  report_ready: { label: '报告就绪', tone: 'success' },
  evidence_insufficient: { label: '证据不足', tone: 'warning' },
  needs_clarification: { label: '需要补充信息', tone: 'purple' },
  out_of_scope: { label: '超出本期范围', tone: 'neutral' },
  failed: { label: '调查失败', tone: 'danger' },
};

export function incidentStatusMeta(status?: string | null): BadgeMeta {
  const key = typeof status === 'string' ? status.trim() : '';
  if (key && Object.prototype.hasOwnProperty.call(INCIDENT_STATUS_META, key)) {
    return INCIDENT_STATUS_META[key] as BadgeMeta;
  }
  return { label: key || '未知状态', tone: 'neutral' };
}

export const INCIDENT_STATUS_FILTER_OPTIONS: ReadonlyArray<{ value: string; label: string }> = [
  { value: 'open', label: '待调查' },
  { value: 'investigating', label: '调查中' },
  { value: 'report_ready', label: '报告就绪' },
  { value: 'evidence_insufficient', label: '证据不足' },
  { value: 'needs_clarification', label: '需要补充信息' },
  { value: 'out_of_scope', label: '超出本期范围' },
  { value: 'failed', label: '调查失败' },
];

const WORKFLOW_STATUS_META: Record<string, BadgeMeta> = {
  queued: { label: '排队中', tone: 'info' },
  running: { label: '调查中', tone: 'active' },
  needs_clarification: { label: '等待补充信息', tone: 'purple' },
  completed: { label: '已完成', tone: 'success' },
  evidence_insufficient: { label: '证据不足', tone: 'warning' },
  out_of_scope: { label: '超出本期范围', tone: 'neutral' },
  failed: { label: '失败', tone: 'danger' },
  cancelled: { label: '已取消', tone: 'neutral' },
};

export function workflowStatusMeta(status?: string | null): BadgeMeta {
  const key = typeof status === 'string' ? status.trim() : '';
  if (key && Object.prototype.hasOwnProperty.call(WORKFLOW_STATUS_META, key)) {
    return WORKFLOW_STATUS_META[key] as BadgeMeta;
  }
  return { label: key || '未知状态', tone: 'neutral' };
}

const ACTIVE_RUN_STATUSES: ReadonlySet<string> = new Set(['queued', 'running']);

/** 运行是否处于进行中（前端据此轮询）。 */
export function isActiveRunStatus(status?: string | null): boolean {
  return typeof status === 'string' && ACTIVE_RUN_STATUSES.has(status);
}

export function runKindLabel(kind?: string | null): string {
  switch (kind) {
    case 'initial':
      return '初始调查';
    case 'follow_up':
      return '追问调查';
    default:
      return kind?.trim() || '—';
  }
}

const STOP_REASON_LABELS: Record<string, string> = {
  report_submitted: '报告已提交',
  budget_exhausted: '调查预算耗尽',
  wall_time_exhausted: '调查时间预算耗尽',
  model_output_invalid: '模型输出无效',
  validation_failed: '报告未通过校验',
  tool_unavailable: '工具不可用',
  out_of_scope: '超出本期范围',
};

export function stopReasonLabel(reason?: string | null): string {
  const key = typeof reason === 'string' ? reason.trim() : '';
  if (!key) return '—';
  return STOP_REASON_LABELS[key] ?? key;
}

/* ------------------------------------------------------------------ */
/* 严重级别 & 环境                                                     */
/* ------------------------------------------------------------------ */

const SEVERITY_META: Record<string, BadgeMeta> = {
  critical: { label: '严重', tone: 'danger' },
  high: { label: '高', tone: 'high' },
  medium: { label: '中', tone: 'warning' },
  low: { label: '低', tone: 'info' },
};

export function severityMeta(severity?: string | null): BadgeMeta {
  const key = typeof severity === 'string' ? severity.trim() : '';
  if (key && Object.prototype.hasOwnProperty.call(SEVERITY_META, key)) {
    return SEVERITY_META[key] as BadgeMeta;
  }
  return { label: key || '未知', tone: 'neutral' };
}

export const SEVERITY_VALUES: ReadonlyArray<string> = ['critical', 'high', 'medium', 'low'];

export const SEVERITY_FILTER_OPTIONS: ReadonlyArray<{ value: string; label: string }> = [
  { value: 'critical', label: '严重（critical）' },
  { value: 'high', label: '高（high）' },
  { value: 'medium', label: '中（medium）' },
  { value: 'low', label: '低（low）' },
];

const ENVIRONMENT_LABELS: Record<string, string> = {
  production: '生产',
  staging: '预发布',
  development: '开发',
  test: '测试',
};

export const ENVIRONMENT_VALUES: ReadonlyArray<string> = [
  'production',
  'staging',
  'development',
  'test',
];

export const ENVIRONMENT_FILTER_OPTIONS: ReadonlyArray<{ value: string; label: string }> = [
  { value: 'production', label: '生产（production）' },
  { value: 'staging', label: '预发布（staging）' },
  { value: 'development', label: '开发（development）' },
  { value: 'test', label: '测试（test）' },
];

/** 环境显示名；未知环境原样展示，不做硬校验。 */
export function environmentLabel(environment?: string | null): string {
  const key = typeof environment === 'string' ? environment.trim() : '';
  if (!key) return '—';
  return ENVIRONMENT_LABELS[key] ?? key;
}

/** “生产（production）”式展示，用于详情与筛选 chips。 */
export function environmentDisplay(environment?: string | null): string {
  const key = typeof environment === 'string' ? environment.trim() : '';
  if (!key) return '—';
  const label = ENVIRONMENT_LABELS[key];
  return label ? `${label}（${key}）` : key;
}

/* ------------------------------------------------------------------ */
/* 报告结论分级                                                        */
/* ------------------------------------------------------------------ */

const REPORT_STATUS_META: Record<string, BadgeMeta> = {
  confirmed: {
    label: '已确认',
    tone: 'success',
    description: '结论已由本轮调查证据确认，并通过报告发布校验。',
  },
  highly_suspected: {
    label: '高度怀疑',
    tone: 'warning',
    description: '现有证据倾向支持该结论，但仍有未确认点或证据限制，请结合人工判断。',
  },
  insufficient_evidence: {
    label: '证据不足',
    tone: 'neutral',
    description: '现有证据不足以确认结论，请勿据此直接处置；可补充线索后继续追问。',
  },
};

export function reportStatusMeta(status?: string | null): BadgeMeta {
  const key = typeof status === 'string' ? status.trim() : '';
  if (key && Object.prototype.hasOwnProperty.call(REPORT_STATUS_META, key)) {
    return REPORT_STATUS_META[key] as BadgeMeta;
  }
  return {
    label: key || '未知分级',
    tone: 'neutral',
    description: '报告分级未在已知枚举中，请谨慎解读并核对引用证据。',
  };
}

/* ------------------------------------------------------------------ */
/* 分诊标签                                                            */
/* ------------------------------------------------------------------ */

export function requestTypeLabel(value?: string | null): string {
  switch (value) {
    case 'status_query':
      return '状态查询';
    case 'troubleshooting':
      return '故障排查';
    case 'advisory':
      return '咨询建议';
    case 'change_intent':
      return '变更意图（仅只读分析）';
    case 'other':
      return '其他';
    default:
      return value?.trim() || '—';
  }
}

export function complexityLabel(value?: string | null): string {
  switch (value) {
    case 'c1':
      return 'C1 · 固定查询';
    case 'c2':
      return 'C2 · 单领域有界调查';
    case 'c3':
      return 'C3 · 本期不支持';
    default:
      return value?.trim() || '—';
  }
}

export function riskLabel(value?: string | null): string {
  switch (value) {
    case 'r0':
      return 'R0 · 低风险';
    case 'r1':
      return 'R1 · 中风险';
    case 'r2':
      return 'R2 · 高风险';
    default:
      return value?.trim() || '—';
  }
}

/* ------------------------------------------------------------------ */
/* 角色、操作者、通知链接                                              */
/* ------------------------------------------------------------------ */

const ROLE_LABELS: Record<string, string> = {
  viewer: '只读成员',
  responder: '响应人',
  admin: '管理员',
  automation: '自动化服务',
};

export function roleLabel(role: string): string {
  return ROLE_LABELS[role] ?? role;
}

const ACTOR_TYPE_LABELS: Record<string, string> = {
  user: '用户',
  agent: '智能体',
  system: '系统',
  service: '服务',
  automation: '自动化',
  tool: '工具',
  worker: '工作进程',
  model: '模型',
};

export function actorTypeLabel(actorType?: string | null): string {
  const key = typeof actorType === 'string' ? actorType.trim() : '';
  if (!key) return '系统';
  return ACTOR_TYPE_LABELS[key] ?? key;
}

/**
 * 通知跳转目标：只接受站内事件路径，其余回退到事件详情。
 * 后端 `link` 预期为 `/incidents/{id}`；不可信字段不直接用于导航。
 */
export function notificationTarget(
  link: string | null | undefined,
  incidentId?: string | null,
): string {
  const fallback =
    typeof incidentId === 'string' && incidentId.trim() !== ''
      ? `/incidents/${encodeURIComponent(incidentId)}`
      : DEFAULT_NEXT_PATH;
  if (typeof link !== 'string' || link.trim() === '') return fallback;
  const trimmed = link.trim();
  const safe = safeNextPath(trimmed);
  // 非法输入被 safeNextPath 折叠为默认值时，改用事件 ID 构造目标。
  if (safe === DEFAULT_NEXT_PATH && trimmed !== DEFAULT_NEXT_PATH) return fallback;
  if (!safe.startsWith('/incidents')) return fallback;
  return safe;
}
