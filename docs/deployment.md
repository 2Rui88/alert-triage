# 部署手册（阶段 0–1）

> 适用范围：阶段 0–1（只读排障闭环）。本手册说明环境分层、镜像构建、生产拓扑、首次部署、滚动升级/回滚、TLS/OIDC/密钥/只读账号接入，以及生产启用门禁。
>
> **验证状态（务必先读）**：本仓库交付时**尚未执行真实环境验收**，也**没有已上线环境**。`deploy/docker-compose.yml` 是本地/演示拓扑（无认证 Mongo、单节点 Redis、无 TLS），**不能直接作为生产编排**。本手册中生产相关步骤是待执行的上线 Runbook 与门禁，而不是已经完成的记录。不要对外声称已上线、已完成真实集成验收或已取得任何效果指标。
>
> 运维/故障处置/备份恢复见 [operations.md](operations.md)；实现约束见 [implementation-design.md](implementation-design.md)，范围与阶段边界见 [落地实现方案.md](落地实现方案.md)。

## 1. 环境分层

配置入口：`APP_ENV`（仅 `development` / `test` / `production`）+ `APP_CONFIG_DIR`（默认 `<project_root>/config`）。加载顺序：非生产 `.env`（不覆盖已有环境变量）→ `config/base.yaml` → `config/environments/<APP_ENV>.yaml` → `${NAME}` 环境变量占位符；生产**不读取** `.env`，只接受部署平台注入的真实环境变量。

| 环境 | 用途 | 配置 profile | 认证 | 模型 / 工具 | 数据与依赖 | 说明 |
|---|---|---|---|---|---|---|
| development | 本地开发、演示 | `APP_ENV=development` | dev 登录（非生产） | `scripted` 模型、`fixtures` 工具可用、Langfuse `noop` | 本地 Compose 无认证 Mongo / 本地 Redis；可用夹具 | 仓库 `.env.example` 对应此层；仅本地占位值 |
| test | 单元/集成/契约测试、CI | `APP_ENV=test` | dev 登录（测试用户） | scripted 模型、fixtures 工具 | 测试用隔离库如 `alert_triage_test`；CI 无真实 Mongo/Redis（集成测试按标记跳过） | 不用于对外演示或部署；`config/environments/test.yaml` 中的 secret 为测试占位 |
| staging / pre-prod（预发/受控灰度） | 真实集成验证、上线门禁演练 | **`APP_ENV=production`**（当前只有三种 profile；预发复用生产断言）+ 预发专用注入值 | 真实企业 OIDC（预发应用/回调） | 真实模型、真实只读源、Langfuse 预发实例 | 独立 Mongo/Redis/网络/账号/密钥；数据与生产隔离 | 使用独立域名（如 `https://alerts-staging.example.com`）与独立 IdP client、数据库、密钥；**禁止**用开发 profile 代替 |
| production | 正式生产 | `APP_ENV=production` | 企业 OIDC + MFA（按组织要求） | 真实模型、真实只读源、Langfuse 生产实例 | 高可用托管/自建认证副本集、Redis HA、备份/PITR | 只有通过 §11 门禁并由授权负责人批准后才可上线/扩大灰度 |

原则：

- 开发/CI 的夹具、scripted 模型、dev 用户、默认秘密永远不得进入预发/生产；生产启动断言会拒绝这些情况（`backend/app/settings.py`）。
- “预发”不是一个额外的 `APP_ENV` 值；它就是使用生产 profile + 预发注入值与预发基础设施。预发必需与生产同样开启 OIDC、Secure Cookie、关闭 docs、关闭 fixture、要求真实模型与 Langfuse。
- 每个环境使用独立的数据存储、OIDC client、webhook secret、模型 key、只读源账号与 TLS 证书；禁止共享生产凭据给预发/测试。
- 阶段 0–1 发布制品 = 后端镜像（一个镜像三种角色：`api-server` / `orchestrator-worker` / `migrate`）+ 前端镜像 + `config/`（已包含在镜像内，随镜像版本化）+ 部署清单/环境变量。`fixtures/` 会随后端镜像打包（按阶段 0 任务约定），但生产配置 `tools.fixture_tools_enabled=false` 会禁用夹具工具；不要把夹具当作生产数据源。

## 2. 镜像构建与制品

构建上下文均为**仓库根目录**（`.dockerignore` 已排除 `.env*`、`.venv`、`node_modules`、`.git`、文档等）：

```bash
# 后端镜像：Python 3.12-slim，非 root（uid/gid 10001），含 git；三角色共用
docker build -f deploy/backend.Dockerfile -t alert-triage-backend:0.1.0 .

# 前端镜像：Node 22 多阶段构建 → Nginx 提供 SPA + /api、/health 反代
docker build -f deploy/frontend.Dockerfile -t alert-triage-frontend:0.1.0 .
```

- 后端镜像执行 `pip install --no-cache-dir -r requirements.lock`（运行依赖锁定；`requirements-dev.lock` 只用于 CI/开发，不进镜像）；复制 `backend/app`、`backend/migrations`、`config`、`fixtures`、`pyproject.toml`。工作目录 `/app`，`PYTHONPATH=/app/backend`，`APP_CONFIG_DIR=/app/config`；默认 `CMD` 为 `uvicorn app.main:app --host 0.0.0.0 --port 8000`；`orchestrator-worker` 用 `python -m app.workers.orchestrator`；迁移用 `python -m app.infra.migrate upgrade`。
- 前端镜像先 `npm ci` 再 `npm run build`（`tsc --noEmit && vite build`），产物位于 `frontend/dist`，运行时只包含静态文件与 Nginx 配置；**不接收任何环境变量/密钥**，浏览器只访问同源 `/api/v1`。
- 镜像内不包含 `.env`、私钥或构建密钥；没有构建参数传递凭据。`git` 是后端镜像唯一额外的系统工具（供只读 Git MCP）；未安装 ssh 客户端（见 §9）。
- 本地构建不等于可发布：正式发布应由 CI 在干净环境构建、生成 SBOM 并做镜像/依赖漏洞扫描，推送镜像仓库并按 **digest** 部署（禁止使用可变 `latest` 标签）。当前 `.github/workflows/ci.yml` 只做测试与“构建但不推送”，尚未配置镜像仓库、签名、SBOM 与扫描，这些属于上线前必须补齐的发布流水线工作。
- `requirements.lock` / `requirements-dev.lock` 为 pip-compile 生成并纳入版本控制；改动依赖必须重新生成 lock 并通过 CI。`frontend/package-lock.json` 同样必须提交并由 `npm ci` 使用。
- 配置 `config/` 随镜像版本化；修改配置/提示词/策略需走新镜像版本与评审，不在运行时热改容器内文件。部署记录需保存镜像 digest 与 git commit。

## 3. 生产拓扑建议（阶段 0–1）

Compose 仅用于本地。生产可采用 Kubernetes / 云容器平台 / VM 编排，组件边界如下：

```text
                    Internet / 企业网络
                           │  HTTPS 443（TLS 终止、HSTS、WAF/限流、仅暴露入口）
                    ┌──────▼───────┐
                    │  Ingress/LB  │   / → frontend；/api、/health、/api/v1/docs(prod禁用)
                    └──────┬───────┘
                           │
                ┌──────────▼──────────┐       （只读源：Git/Loki/Mongo 只读/飞书文档）
                │ frontend (Nginx) ×N │──┐
                └──────────┬──────────┘  │
                           │ /api/ /health/（内部网络，不直接对外）
                ┌──────────▼──────────┐  │      ┌────────────────────┐
                │ api-server ×N       │──┼─────▶│ OIDC IdP（外部）   │
                │ （无状态，会话在Mongo）│  │      └────────────────────┘
                └──────────┬──────────┘  │
                           │             │      ┌────────────────────┐
                ┌──────────▼──────────┐  ├─────▶│ 模型供应商（外部） │
                │ orchestrator-worker │──┘      └────────────────────┘
                │ ×N（租约/检查点）    │───────▶ Langfuse（外部，追踪）
                └──────────┬──────────┘───────▶ 只读 MCP 源（worker 出口）
                           │
             ┌─────────────┴──────────────┐
             │ MongoDB 副本集（认证+TLS）  │  ← 权威：业务/证据/报告/审计/会话/检查点
             │ Redis（缓存/限流，非权威）  │  ← 可降级/可丢；HA 可选但生产配置要求 enabled
             └────────────────────────────┘
```

要点：

- **只对外暴露入口**（Ingress/LB 或 frontend Nginx 的 TLS 端口）；`api-server`、`orchestrator-worker`、MongoDB、Redis 不直接暴露公网；`api-server` 仅在内部网络被 frontend/Ingress 访问。
- `api-server`、`orchestrator-worker` 均可水平扩展：业务状态、会话、租约、检查点、幂等键都在 Mongo；不要配置会话粘滞。API 请求只做校验/入队，不在请求内跑调查。
- 至少 2 个 API 实例与 2 个 worker 实例用于滚动升级与单实例故障；worker 的租约接管与 `lease_owner`/`lease_epoch` 校验需要真实并发/崩溃演练验证（见 §11）。
- 阶段 0–1 **没有** `action-worker`、审批/执行服务、Milvus 或内置 Langfuse 容器。阶段 2+ 的 Milvus 不阻塞本阶段；Langfuse 在开发可 `noop`，生产断言要求配置外部 Langfuse 实例（独立部署、可用性与保留策略由运维负责）。
- Docker 网络不要默认放通全部出口：worker 需要访问模型、Langfuse、只读源（Loki、Git 远端（如使用）、飞书 API）；API 需要访问 OIDC IdP、Mongo、Redis（模型/追踪是否由 worker 使用以实际实现为准）；按最小出口白名单配置防火墙/网络策略。前端容器不需要出网，只需访问 `api-server`。
- 后端镜像以非 root 运行（uid/gid 10001），Compose 已加 `cap_drop: [ALL]`、`no-new-privileges`；生产建议启用只读根文件系统并挂载可写 `/tmp`（`emptyDir`/tmpfs），但启用前需做回归（当前 Compose 未启用 `read_only: true`）。前端 Nginx 容器 master 以 root 运行，worker 进程为 `nginx`；如需完全非 root 前端，需改用非特权 Nginx 镜像/端口并回归。

## 4. 首次部署 Runbook（预发/生产，待真实环境执行）

> 以下为通用步骤；具体命令取决于所选编排平台。**本仓库交付时未在真实预发/生产执行过这些步骤。**

1. **前置审批与范围确认**：确认本次只上线阶段 0–1 范围（只读排障、报告、站内/飞书通知；无审批/执行/C3）；负责人确认已知限制与门禁责任人。
2. **基础设施**：
   - MongoDB：认证 + TLS 副本集或托管服务；创建业务库 `alert_triage`（或约定名称）与最小权限应用账号（读写业务库），迁移账号权限按需单独授予（能创建索引/写 `schema_migrations`）；配置备份/PITR 与恢复演练计划；网络仅允许 API/worker/迁移作业访问。
   - Redis：生产可用实例（TLS/认证/持久化按平台），仅用于缓存/限流/短期协调；网络仅允许 API/worker 访问；明确它可丢。
   - DNS + TLS 证书：`https://alerts.<domain>`（示例）指向入口；TLS 在 Ingress/LB 终止；仅暴露 HTTPS。
   - Langfuse：独立实例（host/public/secret key、保留与权限策略）；确认追踪故障不会阻断业务。
   - 模型供应商：生产 base URL、模型名、API key、额度与限流；确认数据出境/脱敏要求。
3. **身份源**：在 IdP 注册生产/预发 OIDC 机密客户端（授权码 + PKCE），回调 URI 为 `https://<入口域名>/api/v1/auth/oidc/callback`；配置 claims（`sub`、`name`、`email`、`groups` → 角色、`tenant_id`、`allowed_services`）；按 `config/policies/rbac.yaml` 与组织角色映射；验证最小权限账号。
4. **只读数据源**（§9）：创建只读账号/令牌/白名单（Git、Loki、Mongo 只读、飞书文档、飞书通知机器人）并存入密钥管理；先验证“只读”而不能写；配置 `config/sources/*.yaml` 占位符所引用的环境变量（最终清单以 `config/sources/*.yaml` 为准）。
5. **密钥注入**：将 `APP_ENV=production` 与所有必需变量（§10）写入部署平台/密钥管理；不要创建生产 `.env` 文件；为预发/生产分离全部凭据。校验 `SESSION_COOKIE_SECURE=true`、`FRONTEND_BASE_URL=https://...`、`OIDC_*` https、`MODEL_*`、`LANGFUSE_*`、`FEISHU_*`、`MONGODB_URI`、`REDIS_URL`、`ALERT_WEBHOOK_SECRET` 均已注入。
6. **发布制品**：使用 CI 构建并推送的镜像 digest；记录 git commit、lock 文件哈希、配置版本。
7. **迁移作业**：在发布窗口先备份，再以同一后端镜像运行一次 `python -m app.infra.migrate upgrade`（一次性 Job），等待成功；失败则停止后续步骤。校验 `schema_migrations` 含 `0001_initial_indexes`。
8. **启动顺序**：`api-server` 实例（至少 2）→ 等待 `/health/ready` 200；`orchestrator-worker` 实例（至少 2）；`frontend` 及 Ingress。确认 `/health/live`、`/health/ready`、`/healthz` 正常；确认 OpenAPI 文档在 production 被禁用（`/api/v1/docs` 不可用）。
9. **入口与安全验证**：TLS 证书、HSTS、HTTP→HTTPS 重定向、CSP/安全响应头、CORS 仅允许 `FRONTEND_BASE_URL`、Cookie `Secure/HttpOnly/SameSite`、CSRF 校验、Webhook HMAC 与时间戳容差、请求体上限、限流/WAF、`api-server` 不可从公网直连；用非特权账号验证越权拒绝（viewer 不能追问/反馈/调工具；受限 `allowed_services` 不能读其他服务事件）。
10. **真实链路冒烟（预发，非夹具）**：
    - 从真实监控源发送一条受控测试告警（签名使用预发 `ALERT_WEBHOOK_SECRET`），确认 202 建事件、仅一个运行；重复发送确认 200/duplicate 且不重复调查。
    - worker 执行 C1/C2；确认真实只读源返回证据（`source_system`/版本/观察时间/哈希）、报告生成并通过校验、`evidence` 可在工作台打开、时间线/审计可追溯；确认通知（站内/飞书测试频道）送达且无重复。
    - 以真实 OIDC 账号走完整登录 → 列表 → 详情 → 报告/证据 → 追问 → 反馈；验证会话过期/退出行为。
    - 故障抽检：临时停止工具源/模型/Redis/Langfuse（按预发演练窗口），确认降级行为与错误提示符合设计，不编造证据、不重复建事件/通知。
11. **观测与交接**：接入集中日志、指标/看板、告警与值班；配置备份计划与恢复演练；记录已知限制、Runbook 与升级/回滚负责人；由授权负责人签字确认上线门禁。预发验证记录与生产放量批准须留档。

## 5. 滚动升级与回滚

### 5.1 升级顺序（建议）

1. **变更评审与备份**：评审镜像/配置/迁移变更；检查新版本与当前 Mongo 数据/检查点兼容（LangGraph 检查点格式变更需特别验证恢复）；执行备份并确认可恢复；记录回滚目标（上一镜像 digest、上一配置版本、迁移版本）。
2. **构建验证**：CI 全绿（ruff/pytest、前端 lint/test/build、Docker 构建）；镜像扫描/依赖审计通过；预发先演练。
3. **数据库迁移**：以一次性 `migrate` Job 执行 `python -m app.infra.migrate upgrade`；迁移应向后兼容（先加索引/字段，不先删旧结构）。迁移失败则中止发布，不启动新应用版本。
4. **滚动 `api-server`**：逐实例替换，等待新实例 `/health/ready` 200 后再继续；保持至少一个旧实例可用；观察 5xx 与就绪状态。API 无状态，旧/新实例可短暂共存（需保证 API DTO 与 Mongo 数据兼容）。
5. **滚动 `orchestrator-worker`**：逐实例替换，优雅停止（`terminationGracePeriodSeconds` ≥ 30s / Compose `stop_grace_period: 30s`）；在途运行由租约与检查点保障：正常完成或租约过期后被新版本接管；新旧 worker 可短暂共存，但需确认检查点/工作流状态格式兼容，避免旧版本读取新格式。观察 queued 积压、错误率、租约过期。
6. **`frontend` 与入口**：静态资源带内容哈希，可先发布新静态资源再切换入口；`index.html` 使用 `no-cache`；回滚只需切回旧镜像 tag/digest。
7. **迁移后验证**：真实链路冒烟（§4 步骤 10）；确认审计、通知、证据可追溯；清理测试数据只在预发进行（生产不要用测试事件污染审计；必要的话使用专门的受控测试来源）。

**本仓库未提供自动化 CD/金丝雀/灰度控制器**；上述流程需在所选平台实现并在预发演练。上线前必须完成一次预发滚动升级与回滚演练并留档。

### 5.2 回滚

- **应用回滚**：将 `api-server`/`orchestrator-worker`/`frontend` 切回上一版本镜像 **digest**，按反向顺序（先 worker 或 API，视故障而定）；恢复上一配置版本/环境变量。健康检查通过后复验关键链路。
- **配置回滚**：配置在镜像内随版本发布，回滚镜像即回滚配置；环境变量由部署平台版本化。不要直接改运行中容器内的配置文件。
- **迁移回滚**：仅在评审确认安全时执行 `python -m app.infra.migrate downgrade --to <version>`（当前基线 downgrade 会删除其创建的索引，可能导致唯一约束失效，**不作为常规回滚手段**）。优先采用向后兼容迁移 + 应用回滚；数据/索引损坏时才考虑从备份恢复到隔离环境，经负责人批准后执行（见 [operations.md](operations.md) §5）。
- **数据回滚**：`mongorestore` 到生产属高风险操作，仅作为明确批准的事件处置；恢复会丢失备份时间点之后的写入（会话、报告、证据、审计等），必须评估并留存记录。
- **回滚后验证**：`/health/ready`、OIDC 登录、事件/报告/证据可读、worker 能继续处理 queued 运行、无重复通知；查看 `schema_migrations` 与索引是否满足旧版本预期。

## 6. TLS、入口与浏览器安全

- **TLS**：生产必须全程 HTTPS。推荐在 Ingress/LB 终止 TLS（TLS 1.2+/1.3、现代套件、证书自动续期与到期告警），HTTP 80 永久重定向到 HTTPS；HSTS 只在 HTTPS 响应上由边缘发送（`Strict-Transport-Security`）。`deploy/nginx.conf` 本身不配置证书、不发送 HSTS；它为容器内 HTTP:80 服务，本地 Compose 亦为 HTTP。若选择让 Nginx 直接终止 TLS，需要在生产变体中增加 `listen 443 ssl`、证书挂载与协议配置，并回归本手册全部检查；该变体不在仓库交付范围内。
- **入口路径**：Ingress 把所有请求交给 frontend（Nginx）；Nginx 提供 SPA（`/`、`/login`、`/incidents`、`/incidents/:id`、`/notifications` 等回退 `index.html`），并把 `/api/`、`/health/` 原样反代到 `api-server:8000`。**不要**把 `/api/` 之外的未知路径反代到后端，也不要直接暴露 `api-server`。OpenAPI 在 production 由后端禁用。
- **转发头**：`frontend` 的 Nginx 将 `Host`、`X-Forwarded-Proto`（保留边缘传入值，否则 `$scheme`）、`X-Forwarded-For`、`X-Forwarded-Host`、`X-Real-IP` 传给 API，并透传 Cookie/`X-CSRF-Token`/body。**边缘代理必须覆盖（而不是追加）** `X-Forwarded-For`/`X-Forwarded-Proto`/`Host`，防止客户端伪造；只信任已知代理 IP。OIDC 回调与 Secure Cookie 依赖外部 HTTPS 源与正确的 `OIDC_REDIRECT_URI`、`FRONTEND_BASE_URL`。
- **CSP 与安全响应头**（`deploy/nginx.conf`）：`default-src 'self'; base-uri 'self'; object-src 'none'; frame-ancestors 'none'; form-action 'self'; img-src 'self' data:; font-src 'self' data:; style-src 'self' 'unsafe-inline'; script-src 'self'; connect-src 'self'; manifest-src 'self'; worker-src 'self'`；`X-Content-Type-Options: nosniff`、`X-Frame-Options: DENY`、`Referrer-Policy: strict-origin-when-cross-origin`、`Permissions-Policy` 最小化、`Cross-Origin-Opener-Policy: same-origin`、`Cross-Origin-Resource-Policy: same-origin`；HSTS 由 TLS 边缘发送。
  - 前端不使用 `eval`/`new Function`/内联 `<script>`/外部字体/CDN；`script-src 'self'` 不放宽；`style-src 'unsafe-inline'` 仅为兼容可能的内联样式而保留（当前前端可不用）。
  - 如需引入外部资源/监控脚本，必须先评审并显式更新 CSP/`connect-src`，不可随意加 `unsafe-eval` 或通配符。
  - 后端自身也可能输出安全响应头（`security_headers_enabled`）；多层同时输出 CSP 时浏览器按交集执行。调整策略时请同时核对 Nginx 与后端响应，避免意外拦截。
  - 当前前端通过 `window.location.assign('/api/v1/auth/oidc/login?...')` 做整页跳转（不是 HTML 表单提交到 IdP），因此 `form-action 'self'` 与 OIDC 跳转兼容，表单只提交到同源 API。若后续改为表单提交并发生跨域重定向，需要把 IdP 源加入 `form-action` 或改回 JS/链接导航并在预发验证，不要直接删除整条 CSP。当前不使用外部样式/字体/图片/脚本/CDN；`connect-src 'self'` 仅允许同源 API（如未来增加外部追踪/监控须评审并更新 CSP）。
- **其他入口防护**：边缘启用限流、WAF/机器人防护、请求体大小限制（Nginx `client_max_body_size 2m`；后端 `server.max_request_body_bytes` 为 1 MiB，超限由后端拒绝）、访问日志（不记录 Cookie/Authorization）；禁止目录列表；仅发布必要端口；对 `/api/v1/webhooks/alerts/{source}` 按来源做限流与重放保护（HMAC + 时间戳容差 300s）。
- **CORS**：前端与 API 同源，正常浏览器不需要跨域；`server.cors_origins` 仅包含 `FRONTEND_BASE_URL`，生产断言要求 https 且无 `*`。不要为方便调试加宽 CORS。

## 7. OIDC 接入

- **协议**：授权码 + PKCE（机密客户端）；回调 `GET https://<入口域名>/api/v1/auth/oidc/callback`；登录入口 `GET /api/v1/auth/oidc/login`。`OIDC_ISSUER` 必须是 https，后端据此发现/校验 IdP 元数据与 JWKS；生产启动断言要求 issuer、client_id、client_secret、redirect_uri 齐全。
- **IdP 注册**：为预发/生产分别注册客户端；Redirect URI 必须与 `OIDC_REDIRECT_URI` 完全一致（scheme/host/port/path）；授权范围至少 `openid profile email`（如 IdP 需要额外 group/tenant scope 一并在 IdP 与后台配置中约定）；启用 PKCE（S256）；client secret 存密钥管理。
- **Claims 映射**（`config/base.yaml` 的 `auth.oidc` 可调整，默认如下）：`sub` → 用户唯一标识；`name` → 显示名；`email` → 邮箱；`groups` → 角色（映射到 `config/policies/rbac.yaml` 的角色）；`tenant_id` → 租户；`allowed_services` → 允许访问的服务列表（`null` 表示租户内全部，仅由可信身份源决定，绝不信任客户端传入）。缺少/未知角色应默认无权限或拒绝（以实际 RBAC 实现为准），不要放宽为默认 admin。
- **会话**：服务端会话存储于 Mongo `sessions`（令牌哈希、TTL）；浏览器 Cookie 为 `HttpOnly` + `SameSite=Lax`，生产 `Secure`；CSRF token 绑定会话，Cookie 认证的写请求必须带 `X-CSRF-Token`；Webhook 使用独立 HMAC，不走 Cookie/CSRF。会话 TTL 目前为 8 小时（`security.session_ttl_seconds`），是否满足组织策略由安全负责人确认。退出登录清理本地会话；IdP 侧单点登出（RP-initiated logout）未声明支持，如需请单独设计验证。
- **生产禁止 dev 登录**：`auth.mode=oidc`、`dev_users=[]` 由 `production.yaml` 与启动断言强制；不要通过任何环境变量/配置覆盖恢复 dev 登录。首次真实 IdP 联调前，dev 登录只在开发/测试环境使用。
- **验证清单**：登录成功/失败/取消；state/nonce/PKCE 校验；过期/签名错误/错误 audience 的 token 被拒；JWKS 轮换与缓存；时钟偏差；角色/租户/`allowed_services` 映射与越权；会话过期与 CSRF；回调地址与 HTTPS 重定向。**真实企业 IdP 尚未联调验收。**

## 8. 密钥与配置管理

- **原则**：密钥只来自部署平台/密钥管理，运行时注入环境变量；不进镜像、仓库、前端 bundle、日志、追踪、提示词或备份明文；生产不使用 `.env`；不同环境/用途使用不同凭据，最小权限，定期轮换并保留审计。
- **仓库侧防护**：`.env`/`.env.*`、`*.pem`、`*.key` 已被 `.gitignore` 忽略；`.dockerignore` 排除 `.env*` 等，防止进入镜像；前端镜像不接收 env；CI 不打印/不需要生产密钥。提交前仍应运行秘密扫描（当前 CI 未内置 secret scanning，属上线前待补项）。
- **本地占位值**：`.env.example` 只含明显本地占位值（如 `local-dev-only-alert-webhook-secret-change-me`，不以 `dev-` 开头）；生产断言检测默认/开发秘密，必须替换为随机长值。

| 变量（示例） | 用途 | 生产要求 / 来源 | 轮换与注意 |
|---|---|---|---|
| `ALERT_WEBHOOK_SECRET` | 告警 Webhook HMAC 签名校验（`config/alert_sources.yaml`） | 密钥管理注入的长随机值；每个环境独立 | 与发送端同步轮换（无重叠期，需协调窗口）；泄露立即轮换；不要复用其他 secret |
| `OIDC_ISSUER` / `OIDC_CLIENT_ID` / `OIDC_CLIENT_SECRET` / `OIDC_REDIRECT_URI` | 企业 SSO 登录 | 真实 IdP；issuer/redirect 必须 https；secret 来自密钥管理 | 客户端 secret 轮换按 IdP 支持的双 secret/滚动策略执行；回调变更需同步 IdP |
| `MODEL_BASE_URL` / `MODEL_NAME` / `MODEL_API_KEY` | 模型供应商 | 生产 `openai_compatible`；真实 key；额度/限流上限；满足数据合规 | 定期轮换 key；限制额度；日志中禁止出现 key/提示词原文 |
| `LANGFUSE_HOST` / `LANGFUSE_PUBLIC_KEY` / `LANGFUSE_SECRET_KEY` | 模型/节点追踪 | 生产断言必需；独立 Langfuse 实例；按组织要求保留/权限 | key 轮换；追踪前脱敏；Langfuse 故障不得阻断业务 |
| `FEISHU_WEBHOOK_URL` / `FEISHU_WEBHOOK_SECRET` | 飞书通知机器人 | 生产 `enabled: true`；webhook URL 与签名 secret 必须注入；使用测试/运维频道验证 | 泄露后重置机器人；通知去重靠 `dedupe_key`；避免把敏感原文发群 |
| `MONGODB_URI` / `MONGODB_DB_NAME` | 业务库（认证+TLS 副本集） | 独立账号（读写业务库）；密码来自密钥管理；禁止无认证本地 URI | 凭据轮换采用双账号切换；限制来源网络；备份加密 |
| `REDIS_URL` | 缓存/限流 | 带认证/TLS 的可用实例（按平台）；`redis.enabled` 生产必须 true | 密码轮换；Redis 可丢，不存权威数据 |
| `FRONTEND_BASE_URL` | CORS / 通知链接 | 生产必须 `https://` 实际入口源 | 与 DNS/证书一致；改动需回归通知链接与 OIDC 回调 |
| `SESSION_COOKIE_SECURE` | 会话 Cookie Secure | 生产必须 `true` | 不要为排查而关闭；本地 HTTPS 隧道测试才临时置 true |
| 只读源变量（`GIT_*`、`LOKI_*`、`MONGO_READONLY_*`、`FEISHU_APP_*` 等） | 只读 MCP 数据源 | 见 §9 与 `config/sources/*.yaml`（最终变量清单以该目录为准；`.env.example` 同步维护） | 使用只读账号/最小权限；独立于应用写凭据；定期轮换 |
| `APP_ENV` / `APP_LOG_LEVEL` / `APP_CONFIG_DIR` | 运行配置 | `APP_ENV=production`；镜像已设 `APP_CONFIG_DIR=/app/config`；日志级别按需 | 改 `APP_ENV` 会切换完整配置/断言，生产不得设为 development/test |

- **配置变更**：`config/base.yaml`、`config/environments/*.yaml`、`config/policies/*`、`config/prompts/*`、`config/sources/*` 随镜像发布并评审；生产环境变量通过平台版本化；两者变化都要记录在发布单。没有运行时热改配置/密钥的通道；改 env 后滚动重启相应进程。
- **生产启动断言**（`backend/app/settings.py` 的 `_validate_production` 与运行时 `AlertSourceRegistry`，以实际代码为准）：要求 `auth.mode=oidc`、`dev_users=[]`、`session_cookie_secure=true`、`docs_enabled=false`、CORS 与 `frontend_base_url` 为 https 且非 `*`、`model.provider=openai_compatible` 且 base_url/api_key 非空、`tracing.provider=langfuse` 且 host/public/secret 非空、`fixture_tools_enabled=false`、`redis.enabled=true`；若启用飞书则要求 webhook/secret 非空；OIDC 字段齐全且 issuer/redirect URI 为 https；启用的告警源必须有至少 32 字符且不含示例/开发占位词的 HMAC 密钥。**任何一条不满足，API/worker 拒绝启动是正确行为**：补齐真实配置，不要改断言/绕过。
- **应急密钥轮换**：按 [operations.md](operations.md) §6.3 执行；轮换后滚动重启并验证旧凭据失效、新凭据可用；保留审计与事件记录。

## 9. 只读数据源与只读账号接入

阶段 1 的所有工具必须只读；生产禁用夹具工具（`fixture_tools_enabled=false`）。真实只读源未配置/不可用时，工具应返回结构化不可用/降级，**不得**回退到夹具、缓存旧数据冒充新证据或编造内容。具体工具目录、数据源映射、白名单与变量名以 `config/policies/tool_catalog.yaml`、`config/mcp_servers.yaml`、`config/sources/*.yaml` 为准；本节给出账号与部署原则。

| 数据源 | 接入方式 | 只读账号/权限要求 | 部署与注意 |
|---|---|---|---|
| Git | 只读 Git MCP（固定仓库映射 + 只读子命令白名单） | 只读部署 key / 只读机器账号；只允许读取目标仓库；**不得授予写权限**；优先使用只读挂载的本地克隆/镜像 | 后端镜像含 `git`、不含 ssh 客户端：用 HTTPS + 只读令牌，或将只读仓库只读挂载/预克隆进容器（配置的仓库根目录）；若需 SSH，请构建经评审的镜像变体或提供只读挂载，不在生产容器内写入凭据文件。限制仓库根目录出界（配置白名单），不执行写命令 |
| Loki（日志） | Loki 兼容 HTTP API，按模板查询 | 只读查询账号/令牌，限定允许的租户/服务/环境与时间窗；最小数据范围；网络仅 worker 可达 | 禁止使用管理员/写入令牌；日志可能含敏感数据，查询结果进入证据前脱敏；限制返回条数/字节；真实 Loki 联调未验收 |
| MongoDB（工具只读） | 只读 MCP 查询，白名单数据集/字段 | **独立只读账号**，仅授予目标库/集合的 `read` 权限；禁止任何写角色；禁止 `$out`/`$merge`/`$where` 等；白名单集合/字段与数据范围 | **不要复用应用的读写业务账号**；应用 API/worker 为写报告写入业务库所需的业务账号与工具只读账号分离（工具只读账号仅用于 MCP 查询）；网络与审计隔离；查询限制条数/超时；真实只读库联调未验收 |
| 飞书文档 | 只读应用令牌 + 白名单文档 | 飞书应用仅申请读取指定文档/知识库所需的最小权限；文档白名单；不要授予全租户管理权限 | 与通知机器人（`FEISHU_WEBHOOK_*`）分离；文档 token/ID 白名单配置；返回内容脱敏/限长；真实飞书 API 联调未验收 |
| 飞书通知 | 自定义机器人 webhook + 签名 secret | 仅允许发送到指定运维/测试群；不发送敏感原文 | 与文档读取凭据分离；失败重试/去重；验证沙箱/测试频道，不向生产群做演练 |

- 所有真实源凭据的变量名以 `config/sources/*.yaml` 的 `${VAR}` 占位符为准（当前已提供 Git、Loki、MongoDB 只读、飞书文档与夹具配置，并与 `.env.example` 对齐）；缺失凭据时对应工具应明确不可用（`degraded`/错误），不影响其他工具与只读报告生成。**`fixtures/` 与 `fixture.*` 工具仅非生产启用**；生产若发现夹具证据进入报告属严重缺陷。
- 每个源上线前需在预发验证：权限只读性（尝试写应失败）、网络可达性、超时/限流/故障降级、数据范围隔离（service/environment/tenant）、脱敏效果、证据元数据（来源/版本/观察时间/哈希）完整、审计记录可见。
- `config/sources/*.yaml` 与 `.env.example` 是只读源变量的当前清单；上线前仍需按真实环境逐项核对并验证，仓库中的变量存在不代表真实集成已完成。

## 10. 环境变量清单（生产）

完整示例与说明见仓库根目录 [.env.example](../.env.example)。生产（`APP_ENV=production`）至少要注入：

- 运行：`APP_ENV=production`、`APP_LOG_LEVEL`（镜像已设 `APP_CONFIG_DIR=/app/config`；`APP_ENV` 不得为 development/test）。
- 入口：`FRONTEND_BASE_URL=https://<入口域名>`。
- 告警：`ALERT_WEBHOOK_SECRET`（长随机值；不得以 `dev-` 开头）。
- 数据库：`MONGODB_URI`（认证+TLS 副本集 URI）、`MONGODB_DB_NAME`、`REDIS_URL`（认证/TLS）。
- 身份：`OIDC_ISSUER`、`OIDC_CLIENT_ID`、`OIDC_CLIENT_SECRET`、`OIDC_REDIRECT_URI`、`SESSION_COOKIE_SECURE=true`。
- 模型：`MODEL_BASE_URL`、`MODEL_NAME`、`MODEL_API_KEY`。
- 追踪：`LANGFUSE_HOST`、`LANGFUSE_PUBLIC_KEY`、`LANGFUSE_SECRET_KEY`。
- 通知：`FEISHU_WEBHOOK_URL`、`FEISHU_WEBHOOK_SECRET`。
- 只读源：`config/sources/*.yaml` 引用的 `GIT_*`、`LOKI_*`、`MONGO_READONLY_URI`、`FEISHU_APP_*`、`FEISHU_DOC_*` 等；变量名以配置为准，`.env.example` 已保留对应占位分组。上线前必须用真实只读账号验证。
- **不要**在生产注入本地 Compose 专用变量（`FRONTEND_HTTP_PORT`、`FRONTEND_BIND_ADDR`、`FRONTEND_BASE_URL_COMPOSE`、`MONGO_HOST_PORT`、`REDIS_HOST_PORT` 等）；它们仅用于本地 Compose。

## 11. 生产启用检查清单（门禁模板）

> 状态：**以下各项在本仓库交付时均未在真实预发/生产完成核验**（本地构建/单测/夹具测试不等同于真实环境验收）。上线前由负责人逐项验证、留存证据并签字；未满足项不得标记为已交付/已上线。清单聚焦阶段 0–1；完整门禁见 [落地实现方案.md](落地实现方案.md) §15。

### A. 范围与真实集成

- [ ] 明确对外宣称范围仅限阶段 0–1 只读排障 + 报告 + 通知；不存在审批/执行/修复/C3/经验/评测入口；页面/文档/API 不宣称未实现能力。
- [ ] 真实监控告警源已接入：签名校验、时间戳/重放保护、字段映射、重复投递幂等（重复告警不重复建事件/调查）、恢复通知（如适用）在预发验证通过；不以夹具/手工录入冒充正式监控接入。
- [ ] 真实只读 Git/日志(Loki)/Mongo 只读/飞书文档源已接入并验证只读性与范围隔离；缺失/故障时明确降级、不编造证据；真实模型供应商与（若适用）Langfuse 已接入并验证。
- [ ] 真实企业 OIDC IdP 登录、角色/租户/服务范围映射、会话/CSRF/登出在预发验证通过；生产无 dev 登录/默认账号。
- [ ] 生产配置禁用 fixture 工具与 scripted 模型；`fixtures/` 数据不出现在生产报告/证据中。

### B. 安全与合规

- [ ] 入口全 HTTPS + HSTS/重定向；安全响应头/CSP 实测符合预期（无 `unsafe-eval`、无内联脚本、无外部 CDN）；仅暴露入口，`api-server`/Mongo/Redis 不可从公网访问。
- [ ] 严格 OIDC + RBAC/对象级授权、租户与服务范围隔离、viewer/responder/admin 权限矩阵与越权拒绝实测通过；不信任客户端角色/租户/`allowed_services`。
- [ ] 生产启动断言通过；无默认/开发密钥；`SESSION_COOKIE_SECURE=true`；`docs_enabled=false`；CORS 仅 https 正式源且无 `*`；Redis enabled；Langfuse/模型/飞书/OIDC 配置齐全。
- [ ] Webhook HMAC/时间戳/重放/原始 body 校验与限流验证；CSRF 对所有 Cookie 写请求生效；请求体大小/输入 schema 校验；XSS/提示注入/证据伪造/危险命令等对抗测试通过（以真实实现与测试报告为准）。
- [ ] 密钥由密钥管理注入、按环境/用途分离、最小权限、可轮换；仓库/镜像/前端/日志/追踪无密钥与敏感原文；脱敏规则通过验证。
- [ ] 依赖与镜像漏洞扫描、SBOM、镜像签名、秘密扫描纳入发布流水线并通过；`requirements*.lock` / `package-lock.json` 与镜像 digest 可追溯。（**当前仓库 CI 尚未配置这些门禁，需补齐。**）
- [ ] 审计/证据/报告只追加与留存策略、备份加密/访问控制、数据保护/合规审批完成；上线前安全评审与渗透/威胁建模结论已签署。

### C. 可靠性与数据

- [ ] MongoDB 生产副本集（认证+TLS、≥3 成员或托管等价）+ 备份/PITR 已配置；恢复演练成功并记录 RPO/RTO（当前**未执行**、目标未定义）；`schema_migrations`/索引在恢复后完整；审计与幂等键一致。
- [ ] Redis 生产可用/认证/TLS；明确其非权威；清空/故障不造成业务数据丢失；`/health/ready` 降级行为符合设计。
- [ ] 多实例 API/worker 部署、滚动升级、优雅停止；worker 崩溃/租约过期接管、旧 worker 回写被拒、重复/重放/通知失败重试、模型/工具/Redis/Langfuse 故障注入在预发通过；**未授权副作用/重复副作用为 0**（阶段 1 无写动作，重点是重复调查/重复通知/越权读取）。
- [ ] 容量/负载/长稳测试达到预期峰值并留余量；队列积压、模型限流/超时、Mongo 容量/磁盘有容量规划与告警；无状态服务/检查点恢复演练通过。
- [ ] 迁移/升级/回滚/配置变更在预发演练并留档；应用镜像与配置可按 digest 回滚；不兼容迁移有明确恢复方案。

### D. 运维与交付

- [ ] 集中日志（脱敏、保留、访问控制）、指标/看板、告警（健康、队列、worker、模型/工具、通知、Mongo/Redis、证书、备份）与值班/故障处理流程已上线；SLO 已定义；本仓库未内置 `/metrics`/看板/告警规则，需由平台补齐或经负责人确认替代方案。
- [ ] 备份策略、恢复演练记录、密钥轮换演练、事件响应与通知渠道已就绪；运维/应急手册与用户手册已交接并演练。
- [ ] 已知限制清单（[operations.md](operations.md) §8）由负责人确认接受；所有“未验证/未上线”状态如实记录；未把目标指标（如 26%/93.5%）写成已取得成果。
- [ ] 授权负责人批准生产上线/灰度放量；发布与验收记录归档（镜像 digest、配置版本、预发验证证据、签字）。

## 12. 本地可复现验证与真实环境验收的区别

- **本地/CI 可复现**：`scripts/bootstrap.ps1`、`scripts/test.ps1`、`docker build`（两个镜像）、`docker compose ... config`、本地 Compose 冒烟（Mongo rs0 初始化/重启、migrate、健康检查、SPA + `/api` 反代等，视交付时实际验证结果）。这些只证明工程可构建与本机行为，**不是**真实环境验收。
- **真实环境验收（未执行）**：真实告警源、真实只读源、真实模型/Langfuse、真实 OIDC、预发部署、安全事故/并发/故障/恢复/容量演练与验收记录。完成前，README、文档与汇报必须标注“尚未完成真实环境验收”，不得声称已上线或已取得效果指标。
- 交付时实际做过的验证项与未验证项以交付报告为准；本手册不替代真实验收记录。

---

相关文档：[operations.md](operations.md)（健康检查/备份恢复/故障处置/已知限制）· [README.md](../README.md)（快速开始/目录/测试）· [implementation-design.md](implementation-design.md) · [落地实现方案.md](落地实现方案.md)。
