/**
 * 与 docs/implementation-design.md §10 对齐的 API 视图类型。
 *
 * 后端字段可能缺省或为 null；除标识字段外，这里大多声明为可选/可空，
 * 展示层统一使用容错读取函数，避免单个字段异常导致整页崩溃。
 */

export type AuthMode = 'dev' | 'oidc' | (string & {});

export interface DevUser {
  id: string;
  display_name?: string | null;
  roles?: string[] | null;
}

export interface AuthConfig {
  mode?: AuthMode | null;
  oidc_enabled?: boolean | null;
  dev_users?: DevUser[] | null;
}

export interface SessionUser {
  id: string;
  display_name?: string | null;
  email?: string | null;
  tenant_id?: string | null;
  roles?: string[] | null;
  permissions?: string[] | null;
  /** null 表示租户内全部服务。 */
  allowed_services?: string[] | null;
}

export interface SessionView {
  user: SessionUser;
  csrf_token?: string | null;
  expires_at?: string | null;
}

export interface IncidentSummary {
  id: string;
  incident_number?: string | null;
  title?: string | null;
  service?: string | null;
  environment?: string | null;
  severity?: string | null;
  status?: string | null;
  source?: string | null;
  is_manual?: boolean | null;
  is_simulated?: boolean | null;
  alert_count?: number | null;
  first_seen_at?: string | null;
  last_seen_at?: string | null;
  created_at?: string | null;
  updated_at?: string | null;
  latest_run_id?: string | null;
  latest_report_status?: string | null;
}

export interface IncidentListResponse {
  items?: IncidentSummary[] | null;
  next_cursor?: string | null;
}

export interface RunUsage {
  tool_calls?: number | null;
  model_calls?: number | null;
  prompt_tokens?: number | null;
  completion_tokens?: number | null;
  wall_ms?: number | null;
}

/**
 * TriageDecision 的已知字段（与 backend/app/domain/models.py 对齐）。
 * 其余未知字段保留在对象中，由 TriageSummary 以原始 JSON 折叠展示。
 */
export interface TriageDecision {
  request_type?: string | null;
  complexity?: string | null;
  risk?: string | null;
  scenario?: string | null;
  confidence?: number | string | null;
  reasons?: unknown[] | null;
  matched_rules?: unknown[] | null;
  requires_clarification?: boolean | null;
  requires_human_approval?: boolean | null;
  write_intent?: boolean | null;
  classifier_used?: boolean | null;
  classifier_degraded?: boolean | null;
  execution_permitted?: boolean | null;
  [key: string]: unknown;
}

export interface RunView {
  id: string;
  kind?: string | null;
  status?: string | null;
  request_text?: string | null;
  complexity?: string | null;
  handler?: string | null;
  created_at?: string | null;
  started_at?: string | null;
  finished_at?: string | null;
  error_code?: string | null;
  error_message?: string | null;
  clarification_message?: string | null;
  stop_reason?: string | null;
  trace_id?: string | null;
  attempt?: number | null;
  usage?: RunUsage | null;
  triage?: TriageDecision | null;
}

export interface EvidenceReference {
  evidence_id: string;
  source_system?: string | null;
  tool_name?: string | null;
  resource?: string | null;
  version?: string | null;
  observed_at?: string | null;
  is_cached?: boolean | null;
  is_stale?: boolean | null;
  is_simulated?: boolean | null;
  degraded?: boolean | null;
  excerpt?: string | null;
}

export interface EvidenceDetail extends EvidenceReference {
  content?: unknown;
  query?: unknown;
  classification?: unknown;
  content_hash?: string | null;
  metadata?: unknown;
  resource_version?: string | null;
  service?: string | null;
  environment?: string | null;
  created_at?: string | null;
}

export interface CausalClaim {
  claim?: string | null;
  evidence_ids?: string[] | null;
}

export interface Exclusion {
  candidate?: string | null;
  reason?: string | null;
  evidence_ids?: string[] | null;
}

export interface ReportValidatorInfo {
  version?: string | null;
  warnings?: unknown[] | null;
}

export interface GeneratedBy {
  model?: string | null;
  prompt_version?: string | null;
}

export interface ReportView {
  id: string;
  incident_id?: string | null;
  run_id?: string | null;
  status?: string | null;
  summary?: string | null;
  conclusion?: string | null;
  causal_chain?: CausalClaim[] | null;
  exclusions?: Exclusion[] | null;
  unconfirmed?: unknown[] | null;
  next_steps?: unknown[] | null;
  limitations?: unknown[] | null;
  evidence_refs?: EvidenceReference[] | null;
  validator?: ReportValidatorInfo | null;
  generated_by?: GeneratedBy | null;
  created_at?: string | null;
}

export interface IncidentDetail extends IncidentSummary {
  description?: string | null;
  latest_run?: RunView | null;
  report?: ReportView | null;
  clarification_message?: string | null;
}

export interface TimelineItem {
  id: string;
  occurred_at?: string | null;
  action?: string | null;
  title?: string | null;
  actor_type?: string | null;
  actor_id?: string | null;
  run_id?: string | null;
  evidence_ids?: string[] | null;
  summary?: string | null;
}

export interface TimelineResponse {
  items?: TimelineItem[] | null;
}

export interface AskQuestionResponse {
  run_id?: string | null;
  status?: string | null;
  duplicate?: boolean | null;
}

export type FeedbackJudgement = 'yes' | 'no' | 'unsure';

export interface FeedbackPayload {
  report_id?: string | null;
  conclusion_correct: FeedbackJudgement;
  evidence_useful: FeedbackJudgement;
  comment?: string;
}

export interface FeedbackResponse {
  id: string;
}

export interface NotificationView {
  id: string;
  incident_id?: string | null;
  incident_number?: string | null;
  title?: string | null;
  summary?: string | null;
  status_label?: string | null;
  created_at?: string | null;
  read_at?: string | null;
  link?: string | null;
}

export interface NotificationListResponse {
  items?: NotificationView[] | null;
  unread_count?: number | null;
}

export interface IncidentFilters {
  status?: string;
  service?: string;
  environment?: string;
  severity?: string;
}
