import type { TriageDecision } from '../api/types';
import { formatConfidence, looseText, prettyJson } from './format';

/**
 * TriageDecision 的展示模型。
 *
 * 字段名与后端 domain/models.py 对齐（risk / reasons / matched_rules /
 * requires_clarification / write_intent / classifier_used / classifier_degraded），
 * 同时兼容 risk_level、riskLevel 等常见别名与缺失值。
 */
export interface TriageSummaryModel {
  requestType: string | null;
  complexity: string | null;
  risk: string | null;
  scenario: string | null;
  confidence: string | null;
  reasons: string[];
  matchedRules: string[];
  requiresClarification: boolean;
  writeIntent: boolean;
  classifierUsed: boolean;
  classifierDegraded: boolean;
  /** 原始决策 JSON（纯文本，用于“查看原始分诊决策”折叠区）。 */
  raw: string | null;
  isEmpty: boolean;
}

function isRecord(value: unknown): value is Record<string, unknown> {
  return typeof value === 'object' && value !== null && !Array.isArray(value);
}

function firstPresent(record: Record<string, unknown>, keys: string[]): unknown {
  for (const key of keys) {
    const value = record[key];
    if (value !== undefined && value !== null) return value;
  }
  return undefined;
}

function readText(record: Record<string, unknown>, keys: string[]): string | null {
  const value = firstPresent(record, keys);
  if (typeof value === 'string') {
    const trimmed = value.trim();
    return trimmed === '' ? null : trimmed;
  }
  if (typeof value === 'number' || typeof value === 'boolean') return String(value);
  if (value !== undefined) {
    const text = looseText(value);
    return text.trim() === '' ? null : text;
  }
  return null;
}

function readList(record: Record<string, unknown>, keys: string[]): string[] {
  const value = firstPresent(record, keys);
  if (value === undefined) return [];
  if (Array.isArray(value)) {
    return value.map((item) => looseText(item).trim()).filter((item) => item !== '');
  }
  if (typeof value === 'string') {
    const trimmed = value.trim();
    return trimmed === '' ? [] : [trimmed];
  }
  const text = looseText(value).trim();
  return text === '' ? [] : [text];
}

function readFlag(record: Record<string, unknown>, keys: string[]): boolean {
  const value = firstPresent(record, keys);
  return value === true || value === 'true' || value === 1;
}

export function buildTriageSummary(triage: unknown): TriageSummaryModel {
  const empty: TriageSummaryModel = {
    requestType: null,
    complexity: null,
    risk: null,
    scenario: null,
    confidence: null,
    reasons: [],
    matchedRules: [],
    requiresClarification: false,
    writeIntent: false,
    classifierUsed: false,
    classifierDegraded: false,
    raw: null,
    isEmpty: true,
  };
  if (triage === null || triage === undefined) return empty;

  if (typeof triage === 'string') {
    const raw = triage.trim();
    return raw === '' ? empty : { ...empty, raw, isEmpty: false };
  }
  if (!isRecord(triage)) {
    const raw = looseText(triage).trim();
    return raw === '' ? empty : { ...empty, raw, isEmpty: false };
  }

  const record = triage as TriageDecision & Record<string, unknown>;
  const raw = Object.keys(record).length > 0 ? prettyJson(record) : null;

  const requestType = readText(record, ['request_type', 'requestType', 'intent']);
  const complexity = readText(record, ['complexity', 'complexity_level']);
  const risk = readText(record, ['risk', 'risk_level', 'riskLevel']);
  const scenario = readText(record, ['scenario', 'scenario_id', 'scenario_name', 'matched_scenario']);
  const confidenceRaw = firstPresent(record, ['confidence', 'confidence_score']);
  const confidence = confidenceRaw === undefined ? null : formatConfidence(confidenceRaw);
  const reasons = readList(record, ['reasons', 'reason', 'rationale', 'explanations']);
  const matchedRules = readList(record, ['matched_rules', 'matched_rule_ids', 'rules_hit', 'rules']);

  return {
    requestType,
    complexity,
    risk,
    scenario,
    confidence,
    reasons,
    matchedRules,
    requiresClarification: readFlag(record, ['requires_clarification', 'needs_clarification']),
    writeIntent: readFlag(record, ['write_intent', 'has_write_intent']),
    classifierUsed: readFlag(record, ['classifier_used']),
    classifierDegraded: readFlag(record, ['classifier_degraded']),
    raw,
    isEmpty: false,
  };
}
