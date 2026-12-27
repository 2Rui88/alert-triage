# 阶段 0–1 实现设计

> 本文是实现约束，不替代 `docs/落地实现方案.md`。范围严格限定为该方案的阶段 0 与阶段 1：只读排障正式闭环。

## 1. 范围与设计结论

- 阶段 0：工程基础、YAML 配置体系、持久化、认证、可观测性、CI、容器化与测试隔离。
- 阶段 1：真实告警接入 → C1/C2 分诊与有界调查 → 受控只读工具与证据 → 可追溯报告 → 工作台与通知。
- **不实现** C3 多专家编排、Skill 生命周期、人工审批、动作执行、经验库、评测中心；不提供任何生产写接口。
- **C1/C2/C3 拆为三个入口文件是合适的**：`backend/app/orchestration/handlers/c1.py`、`c2.py`、`c3.py`。
  - 每个文件只拥有自己的控制流与结果构建方式，不互相 import。
  - 共用协议在 `orchestration/contracts.py`，分派在 `orchestration/dispatcher.py`。
  - 阶段 1 只实现 C1、C2。`c3.py` 独立存在但返回明确的“本期不支持（out_of_scope）”，不伪造 C3 能力。
  - 后续阶段 2 只需替换 `c3.py` 内实现并补充其测试，不影响 C1/C2 和分派器。

## 2. 分层与依赖方向

```text
api (HTTP / DTO / 鉴权依赖 / CSRF)
  └── application services（incidents / auth / notifications / orchestration / reports）
        ├── domain（纯实体、枚举、校验、策略协议；不依赖 FastAPI/Mongo/Redis）
        └── ports（仓储与外部能力协议）
              └── infra adapters（MongoDB / Redis / MCP / 模型 / Langfuse / 通知渠道）
```

硬性规则：

- `domain/` 不 import FastAPI、Mongo、Redis、httpx、LangGraph。
- `api/routes` 不直接访问 Mongo、模型、MCP 或编排内部；只调用应用服务并把领域结果映射为 DTO。
- `orchestration` 不 import 写适配器或审批模块（阶段 1 不存在这些模块）。
- `tools` 只允许只读工具；`ToolRegistry` 拒绝任何带写语义/未知执行器的工具配置。
- `infra/mongo` 中的文档到领域模型的映射与查询集中在仓储实现；业务模块只依赖 `domain/ports.py`。
- `mcp_servers` 是独立进程入口，不与 FastAPI 共享进程内对象。
- 配置只在 `settings.py`/各模块的配置加载器中解析，业务函数不读取 `os.environ`。

## 3. 目录与文件所有权

```text
backend/app/
  main.py, bootstrap.py, settings.py
  core/                 时间、ID、哈希、错误、日志、分页等无业务工具
  domain/               enums.py, models.py, ports.py, access.py, report_rules.py
  api/                  dependencies.py, errors.py, schemas.py, routes/*.py
  incidents/            service.py（告警/事件/追问/反馈用例）
  auth/                 service.py, rbac.py, oidc.py, sessions.py
  triage/               rules.py, classifier.py, service.py
  orchestration/        contracts.py, dispatcher.py, budget.py, executor.py, handlers/{c1,c2,c3}.py, worker.py
  reports/              validator.py, service.py
  notifications/        service.py, dispatcher.py, channels.py
  tools/                registry.py, gateway.py, redaction.py, cache.py, circuit.py, rate_limit.py, mcp_client.py
  infra/
    mongo.py, repositories.py, indexes.py, redis.py
    models/             openai_compatible.py, scripted.py
    tracing.py
  mcp_servers/          git_server.py, logs_server.py, mongo_server.py, feishu_server.py
  workers/              orchestrator.py
config/
  base.yaml
  environments/{development,test,production}.yaml
  policies/{rbac,triage_rules,c1_scenarios,tool_catalog,redaction,report_policy}.yaml
  prompts/{c2_system,intent_classifier_system}.md
  mcp_servers.yaml
  sources/{git,logs,mongo,feishu}.yaml
fixtures/
  alerts/*.json, evidence/*, model_scripts/*.yaml
frontend/
deploy/
tests/ 或 backend/tests/
```

## 4. YAML 配置体系

- 入口：`APP_ENV`（`development` / `test` / `production`）和 `APP_CONFIG_DIR`。
- 加载顺序：`.env`（仅非生产、不覆盖已有环境变量）→ `base.yaml` → `environments/{env}.yaml` → 环境变量占位符 `${NAME}` / `${NAME:-fallback}`。
- 非生产环境可用 `.env`；`.env` 与真实密钥永不提交。生产环境只使用部署平台注入的环境变量，且启动时执行安全断言（OIDC、非默认密钥、Secure Cookie、关闭 docs、关闭夹具工具等）。
- 配置按职责拆文件：路由规则、C1 固定场景、工具目录、脱敏、RBAC、报告校验、提示词、MCP 源均为 YAML/Markdown，不写入 Python 常量。
- 代码里仅保留结构性常量（HTTP 状态码、枚举值、协议字段名）。

## 5. 数据实体与仓储

MongoDB 集合：`alerts`、`alert_payloads`、`incidents`、`workflow_runs`、`tool_invocations`、`evidence`、`reports`、`feedback`、`notifications`、`sessions`、`audit_logs`、`checkpoints`/`checkpoint_writes`。

- 所有实体含 `id`、`tenant_id`、`created_at`、`updated_at`；时间 UTC aware。
- `alerts.alert_key` 唯一；`incidents.active_incident_key` 唯一稀疏；`workflow_runs.dedupe_key` 唯一；`notifications.dedupe_key` 唯一。
- 审计、证据、已发布报告只追加；仓储不提供修改/删除它们的公开方法。
- 原始告警载荷与业务记录分开保存为 `AlertPayload`，事件只存 `raw_payload_ref`。
- 证据原文是经过脱敏、限长的结果副本；完整原始大日志不进入工作流状态。

### 5.1 主要枚举

- `Complexity`: `c1` / `c2` / `c3`
- `RiskLevel`: `r0` / `r1` / `r2`
- `RequestType`: `status_query` / `troubleshooting` / `advisory` / `change_intent` / `other`
- `AlertStatus`: `firing` / `resolved`
- `IncidentStatus`: `open` / `investigating` / `report_ready` / `evidence_insufficient` / `needs_clarification` / `out_of_scope` / `failed`
- `WorkflowStatus`: `queued` / `running` / `needs_clarification` / `completed` / `evidence_insufficient` / `out_of_scope` / `failed` / `cancelled`
- `ReportStatus`: `confirmed` / `highly_suspected` / `insufficient_evidence`

### 5.2 报告与校验

`DiagnosisReport` 字段：`summary`、`conclusion`、`status`、`causal_chain[{claim,evidence_ids}]`、`exclusions[{candidate,reason,evidence_ids}]`、`unconfirmed[]`、`next_steps[]`、`limitations[]`、`evidence_ids`、`validator`、`generated_by`。

阶段 1 必做的硬校验：

1. 所有引用证据 ID 必须存在，且属于本租户、本事件、**本轮调查**。
2. 证据的 `service` / `environment` 必须与事件匹配；观察时间不得位于未来。
3. `confirmed` / `highly_suspected` 必须至少有一条引用证据和至少一条带证据引用的因果断言。
4. 若引用 `simulated/fixture` 或 `stale` 证据，报告不得为 `confirmed`（降级为 `highly_suspected` 并追加限制说明）。
5. 报告文本（结论、因果、下一步）不得包含可执行的 Shell/写 SQL/破坏性命令；配置在 `report_policy.yaml` 里。
6. 校验错误作为修复反馈回传模型；修复次数受限。仍失败则产出证据不足报告，不发布未校验内容。

完整语义评审、黑板与多专家校验属于阶段 2。

## 6. 认证、权限与请求安全

- 身份来源：生产使用 OIDC 授权码 + PKCE；开发/测试使用 `dev` 登录（显式开关，生产启动断言拒绝）。
- 服务端会话：Mongo `sessions` 存随机令牌 SHA-256，浏览器只持有 `HttpOnly` + `SameSite=Lax`（生产 `Secure`）Cookie。CSRF token 保存在会话中，所有带 Cookie 的写请求必须带 `X-CSRF-Token`。Webhook 使用独立 HMAC，不依赖 Cookie。
- RBAC 配置在 `policies/rbac.yaml`，支持角色继承和权限集合；权限由服务端计算，绝不信任客户端传来的角色/用户/租户。
- 对象级授权：用户身份含 `tenant_id` 与 `allowed_services`（`null` 表示租户内全部服务，管理员/all 仅由服务端身份源决定）；每个事件查询/证据访问都校验租户、服务范围。
- 生产禁用开发登录；开发用户只来自非生产 YAML。

权限集合（阶段 1）：

| 角色 | 权限 |
|---|---|
| viewer | `incidents:read`, `notifications:read`, `notifications:mark_read` |
| responder | viewer + `incidents:create_manual`, `incidents:ask`, `incidents:feedback`, `tools:invoke`, `tools:git:read`, `tools:logs:read`, `tools:mongo:read`, `tools:feishu:read`, `tools:fixture:read` |
| automation | `incidents:read`, `incidents:ask`, `tools:invoke` 及上述只读工具权限（仅内部服务身份） |
| admin | responder + `audit:read`, `admin:tools:read` |

## 7. 只读工具网关

### 7.1 工具名称与执行器

首批工具（均 `mode: read_only`）：

| 工具名 | 参数概要 | 执行器 |
|---|---|---|
| `git.search_code` | `service`, `query`, `path_prefix?`, `limit?` | MCP `git` |
| `git.log` | `service`, `path?`, `limit?` | MCP `git` |
| `git.read_file` | `service`, `path`, `start_line?`, `end_line?` | MCP `git` |
| `logs.search` | `service`, `environment`, `template`, `minutes?`, `limit?` | MCP `logs`（Loki 兼容 API） |
| `mongo.query` | `service`, `environment`, `dataset`, `filter`, `limit?` | MCP `mongo`（只读账号，白名单集合/字段） |
| `feishu.get_document` | `document`, `section?` | MCP `feishu`（白名单文档） |
| `fixture.evidence_search` | `service`, `query`, `limit?` | 进程内测试夹具，仅非生产启用 |

工具目录 `policies/tool_catalog.yaml` 描述：`name/version/description/executor/input_schema/output_schema/required_permissions/timeout_seconds/rate_limit/cache/circuit_breaker/redaction/resource_binding/allowed_complexities/max_output_bytes`。

### 7.2 每次调用流程

1. 查找启用的工具；校验本轮 `allowed_tools`、调用者权限、事件租户与服务范围。
2. 用 JSON Schema 校验参数并拒绝未知字段；强制 `service`/`environment` 与事件一致。
3. Redis/内存限流（工具 × 租户 × 调用者范围）；故障时按配置降级。
4. 缓存查询：键包含租户、权限范围哈希、工具名/版本、规范化参数摘要；只存脱敏结果。命中也要校验范围。
5. 熔断器（按工具）：OPEN 时优先受控旧缓存（标记 `stale=true`），否则结构化降级，不抛出假空结果。
6. 通过 MCP 适配器以只读身份执行；独立超时；输出 Schema、大小与条数校验。
7. 动态脱敏：按配置在返回模型、缓存、追踪、API 边界前执行；密钥/令牌始终删除。
8. 生成不可变 `Evidence`（来源、资源/版本、查询、观察时间、内容哈希、脱敏级别、`is_cached/stale/simulated/degraded`）、`ToolInvocation` 与审计；返回限长结构化结果。
9. 技术失败返回结构化错误；模型不得因失败而编造证据。工具文本是不可信数据，不改变策略。

### 7.3 MCP

- 使用官方 Python MCP SDK 1.x 的 stdio 客户端；配置在 `mcp_servers.yaml`，支持按服务器会话复用或每次调用拉起进程（必须可靠关闭）。
- 内置只读 MCP 服务器（`app.mcp_servers`）：Git（固定仓库映射、只读子进程白名单操作）、日志（Loki 兼容查询模板）、MongoDB（专用只读账号 + 白名单数据集/字段，禁止 `$out/$merge/$where` 等）、飞书文档（白名单文档 + 只读应用令牌）。
- 外部现有只读 MCP 服务器可作为生产接入替换；MCP 自行声明的工具不能自动进入注册表，必须与 YAML 审批目录一致。
- 夹具工具不走真实 MCP，且始终标记 `source_system=fixture`、`is_simulated=true`。

## 8. 分诊与 C1/C2/C3

### 8.1 分诊

- 先执行 `triage_rules.yaml` 的规则：请求类型、复杂度下限、风险下限、场景、命中规则、置信度、`skip_classifier`。
- 必要时调用轻量分类器（严格 JSON；解析有限重试；失败保守回退），分类器只能提升复杂度/风险或补充场景，不能降低规则给出的下限。
- 写意图/高危请求（重启、回滚、删除、全量变更等）风险不低于 R1/R2；阶段 1 永远没有执行权限，只允许生成只读报告与人工建议。
- 低置信但有明确 C1 规则时保持 C1；低置信且分类器主动要求澄清时生成 `needs_clarification`（不调用工具）；分类器不可用/解析失败则保守交给 C2。配置决定阈值。
- 输出 `TriageDecision` 并存入 `WorkflowRun.triage`；服务端计算 `allowed_tools` 与预算，不由模型决定。

### 8.2 C1（固定查询/模板）

`handlers/c1.py`：不调用大模型。按 `c1_scenarios.yaml` 匹配场景，执行固定工具步骤；使用配置模板和证据生成确定性报告，再经过报告校验。支持 `kind: fixed_query` 与 `kind: incident_status`。未配置固定场景时不得被路由到 C1。

### 8.3 C2（单领域有界调查）

`handlers/c2.py`：使用 LangGraph `StateGraph`，状态机为：

```text
reason ──(tool call & budget)──> act ──> reason
  │
  ├──(submit report)──────────────> validate ──(valid)──> finish
  │                                      └──(invalid & repair budget)──> reason
  ├──(budget/time exhausted)──────> fallback ──> finish
  └──(bad model output & retries)──> reason / fallback
```

- `reason` 节点调用模型供应商，输出严格 JSON：`call_tool` 或 `submit_report`。
- 工具调用必须经 ToolGateway；工具失败只记观察缺口，不伪造证据。
- 预算来自 YAML：每轮工具调用上限、模型调用上限、校验打回次数、墙钟时间、单次输出长度。超预算/超时走确定性证据不足报告。
- `validate` 使用报告硬校验；修复反馈回传模型。最终状态只包含结构化报告、证据 ID/元数据与摘要，不保存完整原始日志。
- LangGraph 检查点使用 MongoDB saver（生产）；单元测试可注入内存 saver（仅测试）。`thread_id = run_id`。
- 模型不可用经有限重试后由 worker 作为临时失败处理，保留现场并按配置重试或标 failed。

### 8.4 C3（阶段 2）

`handlers/c3.py` 在阶段 1 只返回 `out_of_scope` 结果；不调用模型/工具。阶段 2 在此实现主控拆解、并行、黑板、聚合与完整校验。

## 9. Worker 与状态持久化

- API 请求只做同步校验、建档、入队；不在请求内跑调查。
- `WorkflowRun` 以 `dedupe_key` 唯一索引保证初始调查只入队一次；追问用 `Idempotency-Key` 防重复。
- `OrchestratorWorker.poll_once()`：原子领取（`queued` 或租约过期的 `running`）→ 心跳续租 → 恢复/执行 → 写报告与状态。所有完成写入校验 `lease_owner`。
- 进程重启后，未完成且租约过期的运行可被其他 worker 接管；C2 利用持久检查点恢复。
- 报告成功保存后，入队站内与飞书通知（唯一 `dedupe_key`）；通知失败有退避重试，不反向影响报告/调查状态。
- 阶段 1 为只读，不存在执行幂等或外部副作用问题；不实现 action-worker。

## 10. HTTP API 契约（`/api/v1`）

统一错误响应：`{"error": {"code": "...", "message": "...", "request_id": "...", "details": ...}}`。

### 10.1 认证

- `GET /auth/config` → `{mode, oidc_enabled, dev_users?: [{id, display_name, roles}]}`（公开）
- `GET /auth/oidc/login` → 302 到 IdP（生产）
- `GET /auth/oidc/callback?code=&state=` → 设会话 Cookie 并 302 回前端
- `POST /auth/dev/login` body `{user_id}` → 设会话 Cookie；返回 `SessionView`（仅 dev/test）
- `GET /auth/session` → `SessionView`：`{user:{id,display_name,email?,tenant_id,roles,permissions,allowed_services},csrf_token,expires_at}`
- `POST /auth/logout`（CSRF）→ 204

所有 Cookie 认证写请求必须带 `X-CSRF-Token`。

### 10.2 告警与事件

- `POST /webhooks/alerts/{source}`（HMAC，非 Cookie；不做 CSRF）
  - Headers：`X-Alert-Timestamp`（Unix 秒）、`X-Alert-Signature`（`sha256=<hex>`，对 `"{timestamp}.{raw_body}"` 做 HMAC-SHA256）。
  - body 为规范告警 JSON：`{source_alert_id?, fingerprint, status, alert_name, title, service, environment, severity, starts_at, description?, labels?}`，字段映射由 `base.yaml` 的 `alert_sources` 配置。
  - 响应 `202`（新建）或 `200`（重复）：`{accepted, duplicate, alert_id, incident_id, incident_number, run_id?, status}`。
- `POST /incidents/manual`（CSRF，`incidents:create_manual`）
  - body `{title, service, environment, severity, description?, alert_name?, labels?, starts_at?}`
  - 响应 `201`：`{incident: IncidentSummary, run_id}`；`is_manual=true`、`is_simulated=true`。
- `GET /incidents?limit=&cursor=&status=&service=&environment=&severity=`（`incidents:read`）
  - 响应 `{items: IncidentSummary[], next_cursor: string|null}`。
- `GET /incidents/{id}`（`incidents:read`）→ `IncidentDetail`
- `GET /incidents/{id}/report` → `ReportView`；未生成返回 `404 REPORT_NOT_AVAILABLE`
- `GET /incidents/{id}/evidence/{evidence_id}` → `EvidenceDetail`
- `GET /incidents/{id}/timeline` → `{items: TimelineItem[]}`
- `POST /incidents/{id}/questions`（CSRF，`incidents:ask`；可选 `Idempotency-Key`）
  - body `{question}`；响应 `202 {run_id, status}`。
- `POST /incidents/{id}/feedback`（CSRF，`incidents:feedback`）
  - body `{report_id?, conclusion_correct: "yes"|"no"|"unsure", evidence_useful: "yes"|"no"|"unsure", comment?}`；响应 `201 {id}`。

统一实体视图：

```json
{
  "incident": {
    "id": "...", "incident_number": "INC-...", "title": "...", "description": "...",
    "service": "...", "environment": "...", "severity": "high", "status": "report_ready",
    "source": "...", "is_manual": false, "alert_count": 1,
    "first_seen_at": "...", "last_seen_at": "...", "created_at": "...", "updated_at": "...",
    "latest_run": {"id": "...", "kind": "initial", "status": "completed", "complexity": "c2",
                   "request_text": "...", "created_at": "...", "finished_at": "..."},
    "report": null
  }
}
```

- `IncidentSummary` 含 `id/incident_number/title/service/environment/severity/status/source/is_manual/alert_count/first_seen_at/last_seen_at/created_at/updated_at/latest_run_id/latest_report_status`。
- `IncidentDetail` 在 summary 基础上增加 `description`、`latest_run: RunView`、`report: ReportView|null`、`clarification_message?`。
- `ReportView`：`{id, incident_id, run_id, status, summary, conclusion, causal_chain, exclusions, unconfirmed, next_steps, limitations, evidence_refs: EvidenceReference[], validator: {version, warnings}, generated_by: {model, prompt_version}, created_at}`。
- `EvidenceReference`：`{evidence_id, source_system, tool_name, resource, version, observed_at, is_cached, is_stale, is_simulated, degraded, excerpt}`。
- `EvidenceDetail` 增加 `content`, `query`, `classification`, `content_hash`, `metadata`。
- `RunView`：`{id, kind, status, request_text, complexity, handler, created_at, started_at, finished_at, error_code, clarification_message?, stop_reason?, trace_id, triage?}`。
- `TimelineItem`：`{id, occurred_at, action, title, actor_type, actor_id, run_id?, evidence_ids?, summary?}`。

### 10.3 通知

- `GET /notifications?limit=20&unread_only=false`（`notifications:read`）→ `{items: NotificationView[], unread_count}`；仅返回当前租户、当前用户可访问事件且 `channel=in_app` 的通知。
- `POST /notifications/{id}/read`（CSRF，`notifications:mark_read`）→ 204
- `NotificationView`：`{id, incident_id, incident_number, title, summary, status_label, created_at, read_at, link}`。链接指向前端 `/incidents/{id}`，需登录才能访问。

### 10.4 健康检查

- `GET /health/live`（公开）→ `200 {status:"ok"}` 只要进程存活。
- `GET /health/ready`（公开）→ Mongo 必须可达；Redis/追踪不可用只报 `degraded`，不影响就绪时返回 200，否则 503。响应不含敏感连接信息。

## 11. 前端路由与行为

- `/login`：OIDC 登录按钮（`auth.mode=oidc`）；开发模式显示服务器下发的 dev 用户选择；支持 `?next=` 安全站内路径。
- `/incidents`：事件列表、状态/服务/严重级别筛选、刷新；loading/empty/error/forbidden 态。
- `/incidents/:id`：状态、分诊摘要、当前报告、证据抽屉/详情、时间线、追问输入、反馈表单、刷新。只有具备权限且登录后才显示操作按钮；无报告时按 run 状态展示调查中/证据不足/澄清中/失败/范围外。不显示任何“执行修复/批准”入口。
- 全局：会话失效跳转登录；API 错误统一呈现；键盘可操作、焦点可见、语义标签、响应式布局；模型/工具内容按纯文本渲染，不使用 `dangerouslySetInnerHTML`。
- SSE 可选，不做硬依赖；列表和调查中事件允许手动/定时轮询。

## 12. 测试与验收计划

测试位于 `backend/tests/`（pytest）与 `frontend/src/**/*.test.ts(x)`（Vitest）。

必须覆盖：

- 配置：YAML 覆盖/占位符、生产断言失败用例；无密钥入库检查。
- 领域/仓储：告警去重、事件只建一次、状态转换、审计追加、租户/服务范围、分页。
- 认证：dev 登录、CSRF 缺失拒绝、viewer/responder/admin 权限矩阵、受限服务无法读其他事件、OIDC 状态/nonce/PKCE/claims 单元测试（mock HTTP）。
- 工具：逐次鉴权、参数越界/未知字段、service 越界、缓存权限隔离与 TTL、限流、熔断/半开、降级/旧缓存、脱敏、MCP stdio 真实调用（临时 Git 仓库）、夹具标记。
- 分诊：规则优先、分类器不能降级、低置信保守、C3 路由到 out_of_scope、写入意图不获得执行能力。
- 编排：C1 固定流程；C2 工具循环、预算耗尽、错误输出重试、引用伪造打回、修复成功、模拟证据降级、没有写工具；检查点恢复（可用测试 saver；生产 Mongo saver 另做真实环境验证）。
- 通知：站内投递、飞书签名与重试、去重。
- 端到端：签名 Webhook 两次 → 一个事件/运行；worker 执行 C2（测试模型 + 夹具 MCP/夹具工具）→ 报告可查、证据可点、通知可用；追问；反馈；越权拒绝。
- 前端：关键组件与 API client 测试、TypeScript 类型检查、生产构建。

不把“未实测的 26%/93.5%”写入任何评分/页面；阶段 1 没有评测中心。

## 13. 真实环境边界（必须如实记录）

仓库可以完整交付代码、配置模板、沙箱测试与部署清单，但阶段 1 的上线门禁还必须在有真实凭据的预发/受控环境完成：

1. 真实监控告警源 + 真实 HMAC 密钥；
2. 真实只读 Git/日志/Mongo/飞书源和只读账号；
3. 真实模型供应商与 Langfuse（如启用）；
4. 真实企业 OIDC 身份源；
5. 真实预发部署、安全/并发/故障演练与验收记录。

在未完成这些验证前，文档、接口和健康检查中必须标记“尚未完成真实环境验收”，不得声称已上线或已取得效果指标。
