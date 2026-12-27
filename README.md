# 观澜 · 告警排障工作台（Alert Triage Platform）

> 面向线上告警的多智能体协同排障与受控处置平台 —— **阶段 0–1 交付：只读排障闭环**。
> 告警接入 → 分级分诊（C1/C2）→ 受控只读取证 → 校验后的诊断报告 → 事件工作台与通知。
> 本阶段**不执行任何修复、审批或写操作**；所有工具只读，报告中不给出可执行危险命令。

> **交付状态（请先读）**
> - 已交付：阶段 0 工程基础与阶段 1 只读排障的代码、配置模板、测试、容器/部署清单、CI 与运维/部署文档。
> - 本地可复现：单元/夹具测试、CI 门禁、镜像构建与本地 Compose 演示；具体验证范围与结果见交付报告与 CI。
> - **尚未完成真实环境验收**：尚未接入真实监控告警源、真实只读 Git/Loki/Mongo/飞书数据源、真实模型/Langfuse、企业 OIDC，也未在真实预发/生产完成安全、并发、故障注入、容量与备份恢复演练。**未上线，未取得任何效果实测数据（不宣称 26% / 93.5% 等指标）。**
> - `deploy/docker-compose.yml` 是本地/演示拓扑（无认证 Mongo、单节点 Redis、无 TLS），不是生产高可用部署。生产门禁见 [docs/deployment.md](docs/deployment.md) §11。

## 1. 项目定位与阶段范围

**解决的问题**：线上告警到达后，值班开发需要快速回答“哪个服务、什么现象、和哪次变更/日志/数据有关、证据是什么、下一步查什么”。观澜把告警接入、分诊路由、有界只读调查、证据沉淀、报告校验、可追溯时间线与通知收拢到一个工作台，并明确区分“已确认 / 高度怀疑 / 证据不足”，证据不足时如实说明而不是编造结论。

**阶段 0（工程基础）**：分层后端骨架、YAML 配置体系与生产安全断言、MongoDB 持久化与版本化索引迁移、Redis 缓存/限流、OIDC/会话/CSRF/RBAC、结构化日志、工具注册表与只读 MCP 适配器、前端工程、CI、容器镜像、本地 Compose、运维/部署文档。

**阶段 1（只读排障正式闭环）**：

- 真实告警接入：`POST /api/v1/webhooks/alerts/{source}`，HMAC-SHA256 签名 + 时间戳容差 + 幂等去重；支持人工样例事件。
- 分诊：规则优先 + 轻量分类器（只在必要时）；C1 固定查询/模板、C2 单领域有界调查；C3 返回 `out_of_scope`（阶段 1 不实现）。
- 只读工具：`git.search_code` / `git.log` / `git.read_file`、`logs.search`、`mongo.query`、`feishu.get_document`、仅非生产的 `fixture.evidence_search`；逐次鉴权、JSON Schema 校验、资源绑定、动态脱敏、缓存隔离、限流、熔断/降级、结构化错误。
- 证据与报告：不可变 `Evidence` / `ToolInvocation`、`DiagnosisReport` 硬校验（引用必须属于本租户/本事件/本轮、模拟或过期证据降级、禁止可执行命令、修复轮次受限）。
- 工作台：登录（OIDC 或开发用户）、事件列表与筛选、事件详情、报告/证据查看、时间线、追问、反馈、通知、加载/空/错误/无权限态、响应式与可访问性；**不出现执行修复/审批入口**。
- 通知：站内通知 + 飞书通知（失败重试、去重，不反向影响报告/调查状态）。
- Worker：`orchestrator-worker` 原子领取、租约/心跳、检查点、重启恢复；API 请求只入队，不等待调查完成。

**明确不在本阶段（阶段 2+）**：C3 多专家并行编排、Skill 生命周期与热加载、经验库/混合检索、离线评测/评测中心、人工审批、动作目录、执行器/action-worker、任何生产写接口。详见 §9。

## 2. 架构简图

```mermaid
flowchart LR
    Browser["浏览器<br/>React + Vite + TS 工作台"]
    Ingress["入口 / 本地 Nginx frontend<br/>同源静态资源 + /api、/health 反代"]
    API["api-server ×N<br/>FastAPI：Webhook / 会话 / 事件 / 报告 / 通知"]
    Worker["orchestrator-worker ×N<br/>C1/C2 有界调查、报告校验、通知入队"]
    Mongo[("MongoDB 副本集<br/>权威业务数据 / 证据 / 审计 / 检查点 / 会话")]
    Redis[("Redis<br/>缓存 / 限流 / 短期协调（非权威）")]
    Model["模型供应商<br/>OpenAI 兼容 / 开发用 scripted"]
    Langfuse["Langfuse 追踪<br/>开发 noop；生产必配"]
    Gateway["ToolRegistry + ToolGateway<br/>逐次鉴权 / 校验 / 脱敏 / 缓存 / 熔断 / 限流"]
    MCP["只读 MCP 服务器（stdio）<br/>Git / Loki 日志 / MongoDB 只读 / 飞书文档"]
    Sources["只读数据源<br/>只读账号/令牌/白名单"]
    Notify["通知<br/>站内 + 飞书"]
    Alert["监控告警源<br/>HMAC 签名 Webhook"]

    Browser -->|HTTPS 生产 / HTTP 本地| Ingress
    Ingress -->|/api/ /health/| API
    API --> Mongo
    API --> Redis
    API -->|入队| Mongo
    Worker -->|领取/续租/写回| Mongo
    Worker --> Redis
    Worker --> Gateway
    Gateway --> MCP
    MCP --> Sources
    Worker --> Model
    Worker -. 追踪 .-> Langfuse
    API -. 追踪 .-> Langfuse
    Alert -->|POST /api/v1/webhooks/alerts/{source}| API
    Worker -->|报告保存后入队| Notify
    API -->|站内通知查询/已读| Mongo
```

要点：

- **模块化单体 + 独立 worker**：`api-server` 只做同步校验、建档、查询与入队；`orchestrator-worker` 执行调查。二者与 `migrate` 共用同一个后端镜像、不同启动命令。
- **MongoDB 是唯一权威业务数据**（事件、运行、证据、报告、审计、会话、检查点、迁移记录）；**Redis 只做缓存/限流/短期协调，清空不影响业务记录**（设计约束）。
- **所有工具只读**，MCP 服务器为独立 stdio 子进程；模型/工具返回内容视为不可信数据，不改变策略；证据必须来自本轮真实调用（或明确标记的夹具/过期/降级状态）。
- **前端与 API 同源**：浏览器只访问 `/api/v1`；生产由 Nginx/入口提供 HTTPS、安全响应头与 CSP，`api-server` 不直接对外暴露。
- **Milvus / Langfuse 不阻塞阶段 0–1 启动**：Milvus 留给阶段 2+，本地 Compose 不包含；Langfuse 开发为 `noop`，生产断言要求配置外部实例。没有 `api-server`/`orchestrator-worker` 对它们的启动依赖。

### 目录结构

```text
.
├── backend/
│   ├── app/                     FastAPI 模块化单体（api/ auth/ incidents/ triage/ orchestration/
│   │                            reports/ notifications/ tools/ mcp_servers/ infra/ workers/ core/ domain/）
│   ├── migrations/versions/     版本化 MongoDB 索引迁移（应用迁移 CLI）
│   └── tests/                   pytest：单元/契约/集成（真实依赖测试按 marker 跳过）
├── frontend/                    React + Vite + TypeScript 事件工作台（Vitest + Testing Library）
├── config/
│   ├── base.yaml                运行配置与策略文件引用
│   ├── environments/            development / test / production 覆盖
│   ├── policies/                RBAC、分诊规则、C1 场景、工具目录、脱敏、报告策略
│   ├── prompts/                 提示词
│   ├── sources/                 只读 MCP 数据源配置（Git/日志/Mongo 只读/飞书）
│   ├── mcp_servers.yaml         已审批 MCP 服务器目录
│   └── alert_sources.yaml       告警来源字段映射与 HMAC 配置
├── fixtures/                    脱敏演示告警、证据快照、模型脚本（夹具，仅非生产）
├── deploy/
│   ├── backend.Dockerfile       Python 3.12-slim 非 root 后端镜像（三角色共用）
│   ├── frontend.Dockerfile      Node 22 多阶段构建 + Nginx 运行时
│   ├── nginx.conf               同源 SPA + /api、/health 反代 + CSP/安全头/gzip/缓存
│   ├── docker-compose.yml       本地栈：mongo(rs0) / mongo-init / redis / migrate /
│   │                            api-server / orchestrator-worker / frontend
│   └── mongo-init.js            幂等副本集初始化（不建索引；索引用应用迁移）
├── scripts/                     本地开发 PowerShell 脚本 + send_test_alert.py（见 scripts/README.md）
├── docs/
│   ├── implementation-design.md 阶段 0–1 实现约束（权威契约）
│   ├── 落地实现方案.md          总体方案与阶段/上线门禁
│   ├── deployment.md            环境分层、构建/部署/回滚、TLS/OIDC/密钥、上线门禁
│   └── operations.md            健康检查、备份恢复演练、故障处置、日志指标、已知限制
├── .github/workflows/ci.yml     CI：Python ruff+pytest、Node lint+test+build、Docker 构建 + compose 校验
├── .env.example                 环境变量模板（仅本地占位值；生产注入真实值）
├── .dockerignore               构建上下文卫生（排除 .env、.venv、node_modules 等）
├── pyproject.toml / requirements*.in / requirements*.lock
└── README.md
```

## 3. 快速开始

前置：Python 3.12；Node.js 22（npm 10）；Docker Desktop / Docker Engine + Compose（Compose 全栈或本地 Mongo/Redis 需要）；PowerShell 5.1+ 或 PowerShell 7（脚本）。依赖锁文件：`requirements.lock`（运行镜像）、`requirements-dev.lock`（开发/CI）、`frontend/package-lock.json`。

### 3.1 Docker Compose 全栈（本地演示，推荐）

```powershell
# 1) 生成 .env（从 .env.example；本地占位值）并安装开发依赖（Docker 运行本身不需要先装依赖）
pwsh scripts/bootstrap.ps1

# 2) 启动：mongo → mongo-init → migrate → api-server/orchestrator-worker → frontend
docker compose --env-file .env -f deploy/docker-compose.yml up -d --build

# 3) 查看状态（mongo-init / migrate 应为 Exited (0)；api-server/mongo/redis/frontend 为 healthy）
docker compose --env-file .env -f deploy/docker-compose.yml ps
```

- 打开 `http://localhost:8080`。开发环境（`APP_ENV=development`）在 `/login` 选择服务器下发的开发用户（viewer / responder / admin），**不是生产认证方式**。
- 发送一条本地演示告警（经 Nginx 同源入口，使用 `.env` 的 `ALERT_WEBHOOK_SECRET` 做 HMAC 签名）：

```powershell
.venv/Scripts/python.exe scripts/send_test_alert.py --base-url http://127.0.0.1:8080
# 相同 fingerprint 再发一次：应返回 200 duplicate，不重复建事件/调查
# 需要新事件时：加 --unique
```

- 该流程在本地走 scripted 模型 + 夹具工具（`development` profile），不调用真实模型/真实只读源；因此它验证的是**产物可运行与只读闭环**，**不是**真实环境验收。
- 查看日志 / 停止：

```powershell
docker compose --env-file .env -f deploy/docker-compose.yml logs -f api-server orchestrator-worker
docker compose --env-file .env -f deploy/docker-compose.yml down      # 保留数据卷
# docker compose --env-file .env -f deploy/docker-compose.yml down -v # ⚠ 同时删除本地数据卷
```

- 端口：前端默认 `127.0.0.1:8080`（可用 `.env` 的 `FRONTEND_HTTP_PORT`/`FRONTEND_BIND_ADDR` 调整）；Mongo/Redis 仅绑定 `127.0.0.1`；`api-server` 不发布端口。若宿主已有 Mongo/Redis 占用 27017/6379，修改 `.env` 的 `MONGO_HOST_PORT`/`REDIS_HOST_PORT`（Compose 内服务仍通过 `mongo:27017`/`redis:6379` 互访）。
- 详细排查见 [docs/operations.md](docs/operations.md)。

### 3.2 宿主机直跑（开发热更新）

只用 Docker 跑 Mongo/Redis，API/worker/Vite 在宿主机：

```powershell
pwsh scripts/bootstrap.ps1         # .env + .venv + 后端/前端依赖
pwsh scripts/infra.ps1 up          # 启动 mongo(mongo-init/rs0) + redis
pwsh scripts/migrate.ps1           # 应用索引迁移（幂等）
pwsh scripts/run-api.ps1           # 终端 A：http://127.0.0.1:8000
pwsh scripts/run-worker.ps1        # 终端 B：orchestrator-worker
pwsh scripts/run-frontend.ps1      # 终端 C：http://127.0.0.1:5173（/api 代理到 8000）
.venv/Scripts/python.exe scripts/send_test_alert.py --base-url http://127.0.0.1:8000   # 终端 D
```

脚本说明、参数、常见问题见 [scripts/README.md](scripts/README.md)。

### 3.3 手动命令（不使用脚本，仅供参考）

```powershell
Copy-Item .env.example .env
python -m venv .venv
.venv/Scripts/python.exe -m pip install -r requirements-dev.lock
npm ci --prefix frontend
docker compose --env-file .env -f deploy/docker-compose.yml up -d --wait mongo redis
docker compose --env-file .env -f deploy/docker-compose.yml run --rm mongo-init

$env:APP_CONFIG_DIR = "$PWD/config"; $env:PYTHONPATH = "$PWD/backend"; $env:APP_ENV = 'development'
.venv/Scripts/python.exe -m app.infra.migrate upgrade
.venv/Scripts/python.exe -m uvicorn app.main:app --host 127.0.0.1 --port 8000
# 第二个终端：.venv/Scripts/python.exe -m app.workers.orchestrator
# 第三个终端：Set-Location frontend; npm run dev
```

> 本机没有 `requirements-dev.lock` 时可临时用 `requirements-dev.in`（未锁定，仅本地），但提交/CI 必须使用锁文件。**API 启动不会隐式创建索引**，首次/迁移后必须执行 `migrate upgrade`（Compose 由 `migrate` 服务自动完成）。

### 3.4 最小验收路径（本地开发）

1. `GET http://127.0.0.1:8080/health/live` → `200 {"status":"ok"}`；`/health/ready` → `200`（Redis 不可用时为 `200` + `degraded`）。
2. 打开工作台 `/login`，用 responder 开发用户登录；事件列表为空/有演示事件。
3. 发送 demo 告警（§3.1）；列表出现事件，worker 执行后状态变为 `report_ready`（或 `evidence_insufficient` 等如实状态）；详情可看报告/证据/时间线；可追问、反馈、查看通知。
4. 再次发送同指纹告警：返回 `duplicate`，事件/运行不重复。
5. 用 viewer 开发用户访问：不能追问/反馈/调用工具，只能读授权范围内事件；用受限 `allowed_services` 用户验证读不到其他服务事件（若配置了）。
6. 这些是本地沙箱/夹具验证；**真实告警源、真实只读源、真实模型、真实 OIDC 与生产环境验收未执行**。

## 4. 配置

### 4.1 配置体系

- 入口：`APP_ENV`（`development` / `test` / `production`）与 `APP_CONFIG_DIR`（默认 `<project_root>/config`；容器内 `/app/config`）。
- 加载顺序：非生产 `.env`（不覆盖已有环境变量）→ `config/base.yaml` → `config/environments/<APP_ENV>.yaml` → `${NAME}` / `${NAME:-fallback}` 占位符。生产**不读 `.env`**，只接受部署平台注入的环境变量。
- 策略与数据源文件：`config/policies/*.yaml`（RBAC、分诊规则、C1 场景、工具目录、脱敏、报告策略）、`config/prompts/*.md`、`config/alert_sources.yaml`、`config/mcp_servers.yaml`、`config/sources/*.yaml`。不要绕过 YAML 把策略写进代码或环境变量。
- 本地开发默认（`development.yaml`）：dev 登录、`scripted` 模型、fixtures 工具开启、Langfuse `noop`、HTTP 可开发。生产由 `production.yaml` + 启动断言强制：OIDC、Secure Cookie、关闭 docs、关闭 fixture 工具、真实模型、Langfuse、飞书凭据等；不满足则拒绝启动。

### 4.2 环境变量

完整模板与说明见 [.env.example](.env.example)。本地占位值**不得**用于生产；生产必须由密钥管理/部署平台注入真实值（清单与门禁见 [docs/deployment.md](docs/deployment.md) §8/§10/§11）。

| 分组 | 变量 | 本地开发 | 生产 |
|---|---|---|---|
| 运行 | `APP_ENV`、`APP_LOG_LEVEL` | `development` / `INFO` | 必须 `production`；日志级别按需；`APP_CONFIG_DIR` 由镜像设为 `/app/config` |
| 入口 | `FRONTEND_BASE_URL` | `http://localhost:5173`（Compose 覆盖为发布端口） | 必须 `https://<入口域名>`；CORS 与通知链接使用 |
| 告警 | `ALERT_WEBHOOK_SECRET` | 明显本地占位值 `local-dev-only-...`（不得以 `dev-` 开头） | 长随机值，密钥管理注入；与发送端同步轮换 |
| 数据 | `MONGODB_URI`、`MONGODB_DB_NAME`、`REDIS_URL` | 本地 `rs0` + `directConnection=true`；Redis 本地 | 认证+TLS 副本集/托管；Redis 认证/TLS；Redis 非权威 |
| 身份 | `OIDC_ISSUER`、`OIDC_CLIENT_ID`、`OIDC_CLIENT_SECRET`、`OIDC_REDIRECT_URI`、`SESSION_COOKIE_SECURE` | dev 模式留空；`false` | 真实 IdP；issuer/redirect 必须 https；`SESSION_COOKIE_SECURE=true` |
| 模型 | `MODEL_BASE_URL`、`MODEL_NAME`、`MODEL_API_KEY` | scripted 模型忽略这些值 | `openai_compatible` + 真实 base/model/key；不得为空 |
| 追踪 | `LANGFUSE_HOST`、`LANGFUSE_PUBLIC_KEY`、`LANGFUSE_SECRET_KEY` | 留空（`noop`） | 生产断言必需；外部 Langfuse 实例 |
| 通知 | `FEISHU_WEBHOOK_URL`、`FEISHU_WEBHOOK_SECRET` | 留空（飞书关闭） | 生产启用飞书时必须两者非空 |
| 只读源 | `GIT_*`、`LOKI_*`、`MONGO_READONLY_URI`、`FEISHU_APP_*`、`FEISHU_DOC_*` 等 | 默认空/注释（fixture 工具替代） | 只读账号/令牌/白名单；**最终变量名以 `config/sources/*.yaml` 为准**；`.env.example` 同步维护 |
| 本地 Compose 专用 | `FRONTEND_HTTP_PORT`、`FRONTEND_BIND_ADDR`、`FRONTEND_BASE_URL_COMPOSE`、`MONGO_HOST_PORT`、`REDIS_HOST_PORT` | 见 `.env.example` 末尾 | 不要注入生产 |

- 本地 `.env` 被 `.gitignore` 与 `.dockerignore` 排除；镜像不烘入任何密钥；前端镜像不接收环境变量。
- 源码环境变量占位符以 `config/base.yaml`、`config/environments/*.yaml`、`config/alert_sources.yaml`、`config/mcp_servers.yaml`、`config/sources/*.yaml` 为准；如文档与配置不一致，由 lead/负责人以配置为准并同步修订文档。
- 更多生产密钥轮换、只读账号与门禁见 [docs/deployment.md](docs/deployment.md) §7–§11。

## 5. 测试与 CI

```powershell
pwsh scripts/test.ps1                      # 后端 + 前端（本地等价 CI）
pwsh scripts/test.ps1 -Scope backend       # ruff check/format + pytest（APP_ENV=test）
pwsh scripts/test.ps1 -Scope frontend      # eslint + vitest run + tsc && vite build
```

后端（从仓库根目录）：

```bash
ruff check backend scripts
ruff format --check backend scripts
APP_ENV=test pytest
```

前端（`frontend/`）：`npm run lint`、`npm test`（`vitest run`）、`npm run build`（`tsc --noEmit && vite build`）。

- 测试位置：`backend/tests/`（pytest；`pyproject.toml` 配置 `pythonpath=["backend"]`、`testpaths=["backend/tests"]`）与 `frontend/src/**/*.test.tsx`（Vitest + Testing Library）。
- 外部依赖测试（真实 MongoDB / Redis / MCP 进程）用标记 `mongo_integration` / `redis_integration` / `mcp_integration` 分组；**CI 的 pytest 不依赖真实 Mongo/Redis**，缺少对应 `TEST_*` 环境时自动跳过；本地需真实依赖时按 `backend/tests/conftest.py` 设置对应环境变量（如 `TEST_MONGODB_URI`）。`mcp_integration` 的临时 Git 仓库等自包含测试按测试实现运行。
- 测试范围（设计目标）：配置/生产断言、领域与仓储/去重/权限范围、认证/CSRF/RBAC/OIDC 单元、工具逐次鉴权/参数/脱敏/缓存隔离/限流/熔断/MCP stdio、分诊规则优先与 C3 out_of_scope、C1/C2 编排/预算/引用伪造打回/模拟证据降级、通知签名重试去重、端到端 webhook→worker→报告/证据/通知→追问/反馈/越权拒绝、前端组件与 API client。
- CI（[.github/workflows/ci.yml](.github/workflows/ci.yml)）：`backend`（Python 3.12，ruff + pytest，`APP_ENV=test`）、`frontend`（Node 22，eslint + vitest + build）、`docker-build`（Compose 配置校验 + 两个镜像构建，不推送、不使用任何生产 secret）。仓库推送/PR 均触发，`workflow_dispatch` 可手动执行。
- 本地验证的通过项与未验证项以交付说明为准；**本地/CI 通过不等于真实环境验收**（见 §8）。

## 6. 部署与运维

- **部署**：[docs/deployment.md](docs/deployment.md) — 环境分层（预发使用 `APP_ENV=production` + 独立注入值）、镜像构建、生产拓扑、首次部署 Runbook、滚动升级/回滚、TLS/入口/CSP、OIDC 接入、密钥管理、只读账号接入、生产启用门禁清单。
- **运维**：[docs/operations.md](docs/operations.md) — 服务职责、健康检查与队列信号、日常启停、MongoDB 副本集与迁移、备份恢复演练步骤、故障处置表、日志/指标现状与建议、已知限制。
- 摘要：后端一个镜像三种角色（`api-server` / `orchestrator-worker` / `migrate`）；前端 Nginx 同源反代 `/api/`、`/health/`；`migrate` 作为一次性作业在 API/worker 启动前执行；入口 TLS 终止、仅暴露前端、Mongo/Redis 内部访问；备份/PITR、监控告警、密钥轮换与真实环境演练属于上线门禁，仓库交付时**尚未执行**。
- 本地 Compose 仅用于本地/演示，**不是**生产发布编排。

## 7. 已知限制与未验证事项

**未验证（如实声明）**

- **真实环境验收尚未执行**：真实监控告警源 + 真实 HMAC 密钥、真实只读 Git/Loki/Mongo/飞书数据源与只读账号、真实模型供应商、真实 Langfuse、真实企业 OIDC IdP、真实预发部署与安全/并发/故障/容量/恢复演练均未完成；本仓库不包含这类验收记录。
- **未上线**；没有任何真实效果指标；不宣称 P95 降幅 26%、拦截率 93.5% 等目标值已达成。页面/文档/汇报不得把目标值写成成果。
- 生产备份/PITR、恢复演练、RPO/RTO、SLO、监控看板与告警规则未建立/未验证；仓库未内置 `/metrics` 端点、Grafana 看板或告警规则（`prometheus-client` 依赖不等同于已暴露指标）。
- 镜像仓库推送、镜像签名、SBOM、漏洞扫描、秘密扫描未配置到当前 CI；这些是上线前待补齐项。
- 未做真实负载/容量/长稳/安全渗透测试；真实多实例并发、租约接管与进程崩溃恢复仅按设计与测试覆盖，需在预发演练。

**已知限制**

- 阶段 1 仅只读：无审批、动作执行、action-worker、C3 多专家、Skill 生命周期、经验库、评测中心；C3 请求返回 `out_of_scope`。
- `development`/`test` 的 dev 登录、scripted 模型、`fixture.*` 工具仅用于非生产；生产断言会拒绝。未完成真实集成前，不能把这些夹具结果当作真实告警/真实数据源的验收。
- 本地 Compose：Mongo 单节点未认证、Redis 单实例、无 TLS、无高可用；仅绑定回环地址；`frontend` Nginx master 为 root、未启用只读根文件系统；不适用于生产/共享网络。
- 阶段 0–1 的 Langfuse 埋点/脱敏完整性未经真实环境验证；生产要求外部 Langfuse 可用，但追踪故障不应阻断业务。
- 备份/恢复命令与 Runbook 已给出，但未在真实预发/生产执行；仓库不提供自动备份/定时恢复演练；Docker 命名卷不是备份。
- worker 无 HTTP 探针，需通过日志与队列/租约状态观测；Nginx 动态上游/`resolver 127.0.0.11` 面向 Compose 网络，其他编排需改用对应 Ingress/Service。
- 更多限制与未验证项见 [docs/operations.md](docs/operations.md) §8 与 [docs/deployment.md](docs/deployment.md) §11；上线前由负责人逐项确认接受。

## 8. 与阶段 2+ 的边界

| 阶段 | 能力 | 本仓库状态 |
|---|---|---|
| 阶段 0 | 工程基础、配置、持久化、认证、CI、容器化、测试隔离、可观测性基线 | **已交付基础**（真实环境验证仍待阶段 5） |
| 阶段 1 | 只读排障闭环：告警接入 → C1/C2 → 只读工具/证据 → 校验报告 → 工作台/通知 | **本仓库交付范围**（真实环境验收未执行） |
| 阶段 2 | C3 主控拆解/并行/黑板/聚合与校验；Skill 版本发布/审核/热加载/回滚；管理界面；经验检索 | **未实现**；`c3.py` 只返回 `out_of_scope`；Milvus 未纳入 Compose |
| 阶段 3 | 动作目录、不可变申请版本、审批中心、独立 action-worker、租约/幂等/核对/真实受控动作 | **未实现**；阶段 1 无任何写/执行接口或写工具；不提供“执行修复/批准”入口 |
| 阶段 4 | 经验候选/审核/发布、Milvus 混合检索、冻结回放、对抗评测、评测中心 | **未实现**；不展示分数/评测结果 |
| 阶段 5 | 生产就绪验证与正式发布：安全评审、负载/长稳、备份恢复与 DR、密钥轮换、审计留存、发布/回滚演练 | **未执行**；见 [docs/deployment.md](docs/deployment.md) §11 门禁清单 |
| 阶段 6 | 全项目落地后的正式效果实测（P95 降幅、拦截率等） | **未执行**；不得提前宣称达标 |

设计已为后续阶段留出边界：`orchestration/contracts.py` + 独立 `handlers/c1.py`、`c2.py`、`c3.py`，工具注册表只接受只读工具，报告校验/证据模型与追加式审计可扩展；但**不要在阶段 1 里提前实现写路径/审批/执行器**。任何新阶段能力需先更新设计、门禁与测试，再进入实现。

## 9. 文档与交付物索引

- [docs/implementation-design.md](docs/implementation-design.md) — 阶段 0–1 实现约束与接口/数据/安全契约（权威设计）。
- [docs/落地实现方案.md](docs/落地实现方案.md) — 总体方案、阶段划分、测试与上线门禁。
- [docs/deployment.md](docs/deployment.md) — 部署手册与生产启用检查清单。
- [docs/operations.md](docs/operations.md) — 运维、健康检查、备份恢复演练、故障处置、已知限制。
- [scripts/README.md](scripts/README.md) — 本地脚本说明与参数。
- [.env.example](.env.example) — 环境变量模板（仅本地占位值）。
- [deploy/](deploy/) — 后端/前端 Dockerfile、Nginx 配置、Compose、Mongo 副本集初始化脚本。
- [.github/workflows/ci.yml](.github/workflows/ci.yml) — CI 门禁与 Docker 构建校验。

---

**再次强调**：本 README 描述的是阶段 0–1 的交付范围与本地可复现能力。真实环境验收（真实告警/只读源/模型/Langfuse/OIDC/预发部署/安全/并发/恢复演练）**尚未完成**，不构成上线声明；在完成 [docs/deployment.md](docs/deployment.md) §11 门禁前，不得对外宣称已上线或已取得效果指标。
