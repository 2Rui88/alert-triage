import { describe, expect, it } from 'vitest';
import {
  formatConfidence,
  formatDateTime,
  formatDateTimeFull,
  formatDuration,
  formatRelativeTime,
  getInitials,
  looseText,
  prettyJson,
  truncateText,
} from './format';
import {
  actorTypeLabel,
  complexityLabel,
  environmentDisplay,
  environmentLabel,
  incidentStatusMeta,
  isActiveRunStatus,
  reportStatusMeta,
  requestTypeLabel,
  riskLabel,
  roleLabel,
  runKindLabel,
  severityMeta,
  stopReasonLabel,
  workflowStatusMeta,
} from './labels';
import { hasAnyPermission, hasPermission, PERMISSIONS } from './permissions';
import { buildTriageSummary } from './triage';
import { makeSession, makeTriage } from '../test/fakeApi';

function localIso(year: number, month: number, day: number, hour: number, minute: number, second = 0) {
  return new Date(year, month - 1, day, hour, minute, second).toISOString();
}

describe('时间与文本格式化', () => {
  it('formatDateTime / formatDateTimeFull 按本地时区补零展示，非法值回退为破折号', () => {
    const iso = localIso(2026, 12, 19, 9, 5, 7);
    expect(formatDateTime(iso)).toBe('2026-12-19 09:05');
    expect(formatDateTimeFull(iso)).toBe('2026-12-19 09:05:07');
    expect(formatDateTime(null)).toBe('—');
    expect(formatDateTime('not-a-date')).toBe('—');
    expect(formatDateTime('')).toBe('—');
  });

  it('formatRelativeTime 使用注入的 now，覆盖刚刚/秒/分/时/天', () => {
    const base = new Date(2026, 11, 19, 12, 0, 0).getTime();
    const ago = (ms: number) => new Date(base - ms).toISOString();
    expect(formatRelativeTime(ago(5_000), base)).toBe('刚刚');
    expect(formatRelativeTime(ago(30_000), base)).toBe('30 秒前');
    expect(formatRelativeTime(ago(5 * 60_000), base)).toBe('5 分钟前');
    expect(formatRelativeTime(ago(3 * 3_600_000), base)).toBe('3 小时前');
    expect(formatRelativeTime(ago(3 * 86_400_000), base)).toBe('3 天前');
    expect(formatRelativeTime(ago(30 * 86_400_000), base)).toBe('2026-11-19 12:00');
    expect(formatRelativeTime(null, base)).toBe('—');
  });

  it('formatDuration 处理不足 1 秒、秒、分钟与小时', () => {
    expect(formatDuration(localIso(2026, 12, 19, 12, 0, 0), localIso(2026, 12, 19, 12, 0, 0))).toBe(
      '不足 1 秒',
    );
    expect(
      formatDuration(localIso(2026, 12, 19, 12, 0, 0), localIso(2026, 12, 19, 12, 0, 42)),
    ).toBe('42 秒');
    expect(
      formatDuration(localIso(2026, 12, 19, 12, 0, 0), localIso(2026, 12, 19, 12, 3, 20)),
    ).toBe('3 分 20 秒');
    expect(
      formatDuration(localIso(2026, 12, 19, 12, 0, 0), localIso(2026, 12, 19, 14, 5, 0)),
    ).toBe('2 小时 5 分');
    expect(formatDuration(null, null)).toBeNull();
    // 结束早于开始/非法时间不返回负数耗时
    expect(
      formatDuration(localIso(2026, 12, 19, 12, 5, 0), localIso(2026, 12, 19, 12, 0, 0)),
    ).toBeNull();
    expect(formatDuration('bad', 'bad')).toBeNull();
  });

  it('formatConfidence 兼容 0–1 小数、百分数数字与字符串', () => {
    expect(formatConfidence(0.86)).toBe('86%');
    expect(formatConfidence(1)).toBe('100%');
    expect(formatConfidence(0)).toBe('0%');
    expect(formatConfidence(86)).toBe('86%');
    expect(formatConfidence('0.5')).toBe('50%');
    expect(formatConfidence('高')).toBe('高');
    expect(formatConfidence(null)).toBeNull();
    expect(formatConfidence('')).toBeNull();
  });

  it('looseText / prettyJson 把任意值转为纯文本（不解释为 HTML）', () => {
    expect(looseText(null)).toBe('');
    expect(looseText('<img src=x onerror=alert(1)>')).toBe('<img src=x onerror=alert(1)>');
    expect(looseText(['a', 'b'])).toBe('a、b');
    expect(looseText({ a: 1 })).toBe('{"a":1}');
    expect(prettyJson({ a: 1 })).toBe('{\n  "a": 1\n}');
    expect(prettyJson('plain')).toBe('plain');
    expect(prettyJson(undefined)).toBe('');
  });

  it('getInitials 与 truncateText 容错', () => {
    expect(getInitials('张三')).toBe('张');
    expect(getInitials('Alice Example')).toBe('AE');
    expect(getInitials('dev-viewer')).toBe('DE');
    expect(getInitials('')).toBe('用');
    expect(truncateText('abcdef', 4)).toBe('abc…');
    expect(truncateText('abc', 4)).toBe('abc');
    expect(truncateText('中文标题很长', 4)).toBe('中文标…');
  });
});

describe('标签映射', () => {
  it('事件/运行状态已知值映射为中文，未知值原样展示', () => {
    expect(incidentStatusMeta('report_ready')).toMatchObject({ label: '报告就绪', tone: 'success' });
    expect(incidentStatusMeta('weird')).toMatchObject({ label: 'weird', tone: 'neutral' });
    expect(workflowStatusMeta('running')).toMatchObject({ label: '调查中', tone: 'active' });
    expect(workflowStatusMeta('failed')).toMatchObject({ label: '失败', tone: 'danger' });
    expect(workflowStatusMeta(null)).toMatchObject({ label: '未知状态' });
  });

  it('只有 queued/running 被视为进行中（决定是否轮询）', () => {
    expect(isActiveRunStatus('queued')).toBe(true);
    expect(isActiveRunStatus('running')).toBe(true);
    expect(isActiveRunStatus('completed')).toBe(false);
    expect(isActiveRunStatus('failed')).toBe(false);
    expect(isActiveRunStatus(null)).toBe(false);
    expect(isActiveRunStatus('')).toBe(false);
  });

  it('严重级别/环境/报告分级/角色/操作者标签', () => {
    expect(severityMeta('critical')).toMatchObject({ label: '严重', tone: 'danger' });
    expect(severityMeta('high')).toMatchObject({ label: '高', tone: 'high' });
    expect(severityMeta(null)).toMatchObject({ label: '未知', tone: 'neutral' });
    expect(environmentLabel('production')).toBe('生产');
    expect(environmentLabel('custom-env')).toBe('custom-env');
    expect(environmentLabel('')).toBe('—');
    expect(environmentDisplay('staging')).toBe('预发布（staging）');
    expect(environmentDisplay('custom')).toBe('custom');
    expect(reportStatusMeta('confirmed')).toMatchObject({ label: '已确认', tone: 'success' });
    expect(reportStatusMeta('highly_suspected')).toMatchObject({ label: '高度怀疑', tone: 'warning' });
    expect(reportStatusMeta('insufficient_evidence')).toMatchObject({ label: '证据不足' });
    expect(reportStatusMeta('unknown_report')).toMatchObject({ label: 'unknown_report' });
    expect(roleLabel('viewer')).toBe('只读成员');
    expect(roleLabel('responder')).toBe('响应人');
    expect(roleLabel('custom')).toBe('custom');
    expect(actorTypeLabel('agent')).toBe('智能体');
    expect(actorTypeLabel(null)).toBe('系统');
  });

  it('运行类型、停止原因、请求类型/复杂度/风险标签', () => {
    expect(runKindLabel('initial')).toBe('初始调查');
    expect(runKindLabel('follow_up')).toBe('追问调查');
    expect(runKindLabel(null)).toBe('—');
    expect(stopReasonLabel('budget_exhausted')).toBe('调查预算耗尽');
    expect(stopReasonLabel('custom_reason')).toBe('custom_reason');
    expect(stopReasonLabel(null)).toBe('—');
    expect(requestTypeLabel('change_intent')).toBe('变更意图（仅只读分析）');
    expect(complexityLabel('c2')).toBe('C2 · 单领域有界调查');
    expect(riskLabel('r2')).toBe('R2 · 高风险');
  });
});

describe('分诊摘要模型', () => {
  it('解析后端 TriageDecision 字段', () => {
    const model = buildTriageSummary(makeTriage());
    expect(model.isEmpty).toBe(false);
    expect(model.requestType).toBe('troubleshooting');
    expect(model.complexity).toBe('c2');
    expect(model.risk).toBe('r1');
    expect(model.scenario).toBe('db_connection_pool');
    expect(model.confidence).toBe('86%');
    expect(model.reasons).toHaveLength(2);
    expect(model.matchedRules).toEqual(['rule-db-pool', 'rule-c2-default']);
    expect(model.requiresClarification).toBe(false);
    expect(model.writeIntent).toBe(false);
    expect(model.raw).toContain('"execution_permitted": false');
  });

  it('兼容别名与字符串/数字形式，标记值容错', () => {
    const model = buildTriageSummary({
      requestType: 'status_query',
      complexity_level: 'c1',
      risk_level: 'r0',
      scenario_id: 'known_scenario',
      confidence_score: 0.42,
      reasons: '单条依据',
      matched_rule_ids: 'rule-a',
      needs_clarification: true,
      has_write_intent: 1,
      classifier_used: 'true',
      classifier_degraded: true,
    });
    expect(model.requestType).toBe('status_query');
    expect(model.complexity).toBe('c1');
    expect(model.risk).toBe('r0');
    expect(model.scenario).toBe('known_scenario');
    expect(model.confidence).toBe('42%');
    expect(model.reasons).toEqual(['单条依据']);
    expect(model.matchedRules).toEqual(['rule-a']);
    expect(model.requiresClarification).toBe(true);
    expect(model.writeIntent).toBe(true);
    expect(model.classifierUsed).toBe(true);
    expect(model.classifierDegraded).toBe(true);
  });

  it('空值/字符串/未知结构安全处理', () => {
    const empty = buildTriageSummary(null);
    expect(empty.isEmpty).toBe(true);
    expect(empty.raw).toBeNull();
    expect(buildTriageSummary(undefined).isEmpty).toBe(true);
    expect(buildTriageSummary('')).toMatchObject({ isEmpty: true });
    const rawString = buildTriageSummary('not-json-decision');
    expect(rawString.isEmpty).toBe(false);
    expect(rawString.raw).toBe('not-json-decision');
    const unknownObject = buildTriageSummary({ custom_field: 'x' });
    expect(unknownObject.isEmpty).toBe(false);
    expect(unknownObject.raw).toContain('custom_field');
  });
});

describe('权限判断（仅用于 UI 显隐）', () => {
  it('按 permissions 数组判断，缺失时 fail closed', () => {
    const viewer = makeSession('viewer').user;
    const responder = makeSession('responder').user;
    expect(hasPermission(viewer, PERMISSIONS.incidentsRead)).toBe(true);
    expect(hasPermission(viewer, PERMISSIONS.incidentsAsk)).toBe(false);
    expect(hasPermission(viewer, PERMISSIONS.incidentsFeedback)).toBe(false);
    expect(hasPermission(responder, PERMISSIONS.incidentsAsk)).toBe(true);
    expect(hasPermission(responder, PERMISSIONS.incidentsFeedback)).toBe(true);
    expect(hasAnyPermission(viewer, [PERMISSIONS.incidentsAsk, PERMISSIONS.incidentsRead])).toBe(true);
    expect(hasAnyPermission(null, [PERMISSIONS.incidentsRead])).toBe(false);
    expect(hasPermission({ id: 'x' }, PERMISSIONS.incidentsRead)).toBe(false);
  });
});
