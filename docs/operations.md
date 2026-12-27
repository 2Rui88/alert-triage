# 运维与故障处置手册（阶段 0–1）

> 适用范围：阶段 0（工程基础）与阶段 1（只读排障闭环）。本手册覆盖健康检查、日常启停、MongoDB 副本集与迁移、备份恢复演练、常见故障处置、日志与观测、已知限制。
>
> **验证状态（务必先读）**：仓库交付时只在本地开发环境与 CI 中做过构建、单元/夹具测试和本地 Compose 冒烟。**真实预发/生产环境验收尚未执行**：尚未接入真实告警源、真实只读数据源、真实模型/Langfuse、企业 OIDC，也未完成备份恢复、并发/故障注入、安全与容量演练。`deploy/docker-compose.yml` 是本地/演示拓扑，不是生产高可用部署。生产门禁与部署方式见 [deployment.md](deployment.md) 与 [implementation-design.md](implementation-design.md) 第 13 节。

## 1. 服务与数据职责

| 服务 / 进程 | 职责 | 数据是否权威 | 对外暴露 | 健康检查 |
|---|---|---|---|---|
| `mongo` | 业务记录、证据、报告、审计、会话、工作流检查点、`schema_migrations` | **是**（唯一权威业务库） | 仅 `127.0.0.1:27017`（本地约定） | `mongosh` `db.adminCommand('ping')` |
| `mongo-init` | 一次性初始化单节点副本集 `rs0`，幂等 | 否 | 无 | 一次性任务，退出码 0 即成功 |
| `migrate` | 一次性执行 `python -m app.infra.migrate upgrade`，创建/升级索引与版本记录 | `schema_migrations` 写入 | 无 | 一次性任务，退出码 0 即成功 |
| `redis` | 工具结果 TTL 缓存、限流计数、短期协调 | **否**（可随时清空，丢失只影响缓存/限流） | 仅 `127.0.0.1:6379`（本地约定） | `redis-cli ping` |
| `api-server` | FastAPI：Webhook 接入、会话/OIDC、事件/报告/证据查询、追问/反馈、通知已读 | 读写 Mongo；Redis 降级可用 | **不发布端口**，仅经 `frontend` 反代 `/api/`、`/health/` | `GET /health/ready`（Mongo 必需；Redis 仅降级） |
| `orchestrator-worker` | 领取 `workflow_runs`、运行 C1/C2、调用只读工具、写报告/证据/通知 | 读写 Mongo；读 Redis 缓存 | 无 HTTP 端口 | 无 HTTP 探针，见 §2.3 |
| `frontend` | Nginx：SPA 静态资源 + 同源反代 `/api/`、`/health/` | 无状态 | 本地 `127.0.0.1:8080`（可配置） | `GET /healthz`（静态探针） |

阶段 0–1 **不存在任何执行修复/审批/写操作的入口**。系统对外部系统的副作用只有：只读查询（Git/Loki/Mongo 只读/飞书文档）、告警通知（飞书，可选）以及模型/Langfuse 调用。不要把它当作可执行处置的系统来运维。

**Milvus 与 Langfuse**：阶段 0–1 的业务路径不依赖它们，`deploy/docker-compose.yml` 不包含这两个服务，也不会阻塞 `api-server` / `orchestrator-worker` 启动。Langfuse 在开发环境为 `noop`，生产配置断言要求 `tracing.provider=langfuse` 且提供 host/public/secret key——生产请将其作为外部托管服务运营（见 [deployment.md](deployment.md)）。Milvus 留给阶段 2+（经验向量检索）。

## 2. 健康检查与就绪判定

### 2.1 后端探针（根路径，不在 `/api/v1` 内）

| 端点 | 语义 | 期望 |
|---|---|---|
| `GET /health/live` | 进程存活，不检查依赖 | `200 {"status":"ok"}` |
| `GET /health/ready` | MongoDB 必须可达；Redis 不可用只报 `degraded`，不阻断就绪（追踪不参与该探针） | Mongo 正常时 `200`（Redis 正常为 `status:"ok"`，Redis 不可用为 `status:"degraded"`）；Mongo 不可达时 `503`（`status:"unavailable"`）；响应含 `checks.mongodb/checks.redis/environment`，不含连接串/密钥 |
| `GET /healthz`（Nginx） | 前端静态容器存活，不依赖 API | `200 ok` |
| `GET /api/v1/docs`、`GET /api/v1/openapi.json` | OpenAPI（仅开发/测试；生产 `docs_enabled=false`） | 开发可用，生产 404/禁用 |

```bash
# Compose 本地：经前端同源入口
curl -sS -i http://127.0.0.1:8080/health/live
curl -sS -i http://127.0.0.1:8080/health/ready

# 直接查容器（api-server 未发布端口）
docker compose --env-file .env -f deploy/docker-compose.yml exec -T api-server \
  python -c "import urllib.request; print(urllib.request.urlopen('http://127.0.0.1:8000/health/ready', timeout=4).read().decode())"
```

PowerShell 可用 `Invoke-RestMethod http://127.0.0.1:8080/health/ready`；宿主机直跑 API 时地址为 `http://127.0.0.1:8000`。

> 若实际返回字段与接口契约有出入，以 `backend/app/api/routes` 的实现与 [implementation-design.md](implementation-design.md) §10.4 为准，并同步修订本表。

### 2.2 Compose 健康检查

`docker compose ... ps` 中：

- `mongo`：`mongosh --eval "db.adminCommand('ping').ok"`，`healthy` 表示已接受连接（不依赖任何业务集合）。
- `redis`：`redis-cli ping`。
- `api-server`：`python` 请求 `http://127.0.0.1:8000/health/ready`，返回 200 才 healthy（Mongo 不可用会 unhealthy）。
- `frontend`：`wget -q -O /dev/null http://127.0.0.1/healthz`。
- `mongo-init` / `migrate`：一次性容器，`Exited (0)` 表示成功；`api-server`、`orchestrator-worker` 通过 `depends_on: condition: service_completed_successfully` 等待它们。
- `orchestrator-worker`：**没有 HTTP 服务，因此没有容器 healthcheck**。不要把它显示 `Up` 当作“处理正常”，需结合日志与 Mongo 队列状态判断（见 §2.3）。

### 2.3 Worker 与队列的“业务健康”检查

本地（无认证）可直接在 `mongo` 容器里查询 `alert_triage` 库。字段名与 `backend/app/domain/models.py` 一致：

```bash
COMPOSE="docker compose --env-file .env -f deploy/docker-compose.yml"

# 1) 各状态运行数量（queued/running/completed/evidence_insufficient/failed/...）
$COMPOSE exec -T mongo mongosh --quiet "mongodb://127.0.0.1:27017/alert_triage?replicaSet=rs0&directConnection=true" \
  --eval 'printjson(db.workflow_runs.aggregate([{$group:{_id:"$status",n:{$sum:1}}},{$sort:{_id:1}}]).toArray())'

# 2) 卡住的 running（租约已过期，等待被重新领取）
$COMPOSE exec -T mongo mongosh --quiet "mongodb://127.0.0.1:27017/alert_triage?replicaSet=rs0&directConnection=true" \
  --eval 'printjson(db.workflow_runs.find({status:"running", lease_expires_at:{$lt:new Date()}}, {status:1, lease_owner:1, lease_expires_at:1, attempt:1, updated_at:1}).limit(20).toArray())'

# 3) 最早排队的运行（判断是否有积压）
$COMPOSE exec -T mongo mongosh --quiet "mongodb://127.0.0.1:27017/alert_triage?replicaSet=rs0&directConnection=true" \
  --eval 'printjson(db.workflow_runs.find({status:"queued"}, {status:1, created_at:1, available_at:1, kind:1}).sort({created_at:1}).limit(10).toArray())'

# 4) 通知积压 / 死信（pending/sending/sent/dead_letter）
$COMPOSE exec -T mongo mongosh --quiet "mongodb://127.0.0.1:27017/alert_triage?replicaSet=rs0&directConnection=true" \
  --eval 'printjson(db.notifications.aggregate([{$group:{_id:"$status",n:{$sum:1}}},{$sort:{_id:1}}]).toArray())'

# 5) 最近的失败运行（error_code / stop_reason 用于定位）
$COMPOSE exec -T mongo mongosh --quiet "mongodb://127.0.0.1:27017/alert_triage?replicaSet=rs0&directConnection=true" \
  --eval 'printjson(db.workflow_runs.find({status:"failed"},{incident_id:1,handler:1,error_code:1,error_message:1,updated_at:1}).sort({updated_at:-1}).limit(10).toArray())'
```

判读建议：

- `queued` 持续增长且 worker 日志无动作 → worker 未运行 / 连不上 Mongo / 凭证或库名错误。
- 少量 `running` 且 `lease_expires_at` 在将来 → 正常在途；租约过期后其他 worker 可接管（幂等由唯一索引与 `lease_owner`/`lease_epoch` 校验保证）。
- 大量 `running` 且租约长期过期 → worker 崩溃或卡死；重启 worker 通常可接管。不要手工把状态改成完成。
- `failed` 的运行先看 `error_code`/`error_message` 与 worker 日志。模型不可用属于可重试失败，重试次数由 `worker.max_attempts` / 退避配置控制；超过后保持 `failed` 并保留现场。
- `out_of_scope` 不一定是故障：C3 类请求在阶段 1 有意返回 `out_of_scope`（不调用模型/工具），工作台应如实展示“本期不支持”。
- `evidence_insufficient` 是受控的诚实结果：工具失败/证据不足时不编造结论。
- `notifications` 的 `dead_letter` 需要人工检查飞书配置/密钥，报告与调查状态不因通知失败而回滚；修复后按通知重试/重发流程处理，不要重置整条事件。

## 3. 日常启停与本地操作

### 3.1 一次性准备

```bash
# 仓库根目录；脚本会复制 .env、创建 .venv、安装 Python/前端依赖（幂等）
pwsh scripts/bootstrap.ps1            # Windows PowerShell 5.1+ / PowerShell 7
# 或手动：cp .env.example .env
```

`.env` 仅用于本地；其中的 webhook secret、模型 key、OIDC secret 等均为占位值。`scripts/bootstrap.ps1` 默认不覆盖已存在的 `.env`（`-ResetEnv` 会先备份旧文件）。

### 3.2 Compose 全栈（本地/演示）

```bash
COMPOSE="docker compose --env-file .env -f deploy/docker-compose.yml"

$COMPOSE up -d --build      # 启动 mongo → mongo-init → migrate → api-server/worker → frontend
$COMPOSE ps                 # 查看状态；mongo-init/migrate 应为 Exited (0)
$COMPOSE logs -f api-server orchestrator-worker
$COMPOSE logs --tail=200 api-server
$COMPOSE restart api-server
$COMPOSE up -d --no-deps --build api-server   # 仅重建并滚动重启 API
$COMPOSE down               # 停止并删除容器/网络；保留 mongo-data、redis-data 卷
$COMPOSE down -v            # ⚠ 同时删除数据卷（本地数据全部丢失，不可恢复）
```

- 浏览器入口：`http://localhost:8080`。开发环境 `APP_ENV=development` 使用 dev 登录（`/login` 显示服务器下发的开发用户选择，不是生产认证方式）。
- 仅前端、Mongo/Redis 端口发布到宿主；`api-server` 不发布端口。需要临时调试 API 时优先用 `exec`；如确需映射，可临时加 `ports` 或在另一份 override 文件中映射到 `127.0.0.1`，不要提交到默认 compose。
- 修改 `.env` 后需要重建/重启相关容器（`$COMPOSE up -d --force-recreate api-server orchestrator-worker`）才会生效；`migrate` 每次 `up` 会重新运行（幂等）。
- 生产不要使用本 compose 作为发布编排（见 [deployment.md](deployment.md)）。

### 3.3 宿主机直跑（热更新开发）

```powershell
pwsh scripts/bootstrap.ps1
pwsh scripts/infra.ps1 up        # 只启动 mongo + redis + mongo-init，校验副本集就绪
pwsh scripts/migrate.ps1         # 应用索引迁移（幂等）
pwsh scripts/run-api.ps1         # http://127.0.0.1:8000 ，可加 -Reload
pwsh scripts/run-worker.ps1      # 第二个终端
pwsh scripts/run-frontend.ps1    # 第三个终端，Vite http://127.0.0.1:5173（/api 代理到 8000）
```

- 停止：各终端 `Ctrl+C`；`pwsh scripts/infra.ps1 down` 停止本地数据容器（卷保留）。
- 本地开发默认 `APP_ENV=development`、dev 登录、scripted 模型、fixtures 工具；这些都由 `config/environments/development.yaml` 决定，不需要改代码。
- 端口冲突：`scripts/run-api.ps1 -Port 8001`；`scripts/infra.ps1` 使用 `.env` 的 `MONGO_HOST_PORT`/`REDIS_HOST_PORT`；宿主已有 MongoDB/Redis 时改这两个端口或停止宿主服务（并同步 `MONGODB_URI`/`REDIS_URL`）。

### 3.4 发送一条本地演示告警

辅助脚本 `scripts/send_test_alert.py` 用 `.env` 中的 `ALERT_WEBHOOK_SECRET` 对规范告警体做 HMAC 签名并 POST 到 `/api/v1/webhooks/alerts/order-monitor`：

```powershell
# 经 Compose 前端入口（同源 /api）
.venv/Scripts/python.exe scripts/send_test_alert.py --base-url http://127.0.0.1:8080
# 宿主机直跑 API
.venv/Scripts/python.exe scripts/send_test_alert.py --base-url http://127.0.0.1:8000
```

脚本参数与默认载荷见 `scripts/README.md`。重复发送同一指纹（`fingerprint`）的告警应返回 `duplicate`/`200` 且不重复建事件/调查；这是幂等性的手工冒烟方式。

## 4. MongoDB 副本集与迁移

### 4.1 本地单节点副本集（rs0）

- `mongo` 以 `--replSet rs0 --bind_ip_all` 启动；`mongo-init` 在首次启动时执行 `rs.initiate({_id:"rs0", members:[{_id:0, host:"mongo:27017"}]})` 并等待 `PRIMARY`，已有卷时跳过初始化、只等待主节点。
- 幂等性：`mongo-init` 可重复执行；容器重启/宿主重启后卷保留，再次执行只会确认 `rs0` 仍是 PRIMARY。`scripts/infra.ps1 up` 与 Compose `up` 都会再跑一次。
- 宿主机连接需带 `directConnection=true`（成员广播地址是 Compose 网络内的 `mongo:27017`）：`.env` 默认 `mongodb://127.0.0.1:27017/alert_triage?replicaSet=rs0&directConnection=true`。Compose 内服务使用 `mongodb://mongo:27017/alert_triage?replicaSet=rs0`。
- 验证：

```bash
$COMPOSE exec -T mongo mongosh --quiet --eval 'printjson({ok: rs.status().ok, set: rs.status().set, primary: rs.status().members.filter(m => m.stateStr === "PRIMARY").map(m => m.name)})'
$COMPOSE exec -T mongo mongosh --quiet --eval 'printjson(rs.conf().members.map(m => m.host))'
```

常见异常：`mongo-init` 超时、日志提示 `configured members: ...` 或 `replica set name mismatch`。通常是因为复用了**旧数据卷**（例如曾在别的 Compose 项目/主机名下初始化，成员地址不同，或 `MONGO_REPLICA_SET` 改了名）。本地处理：

1. 先确认数据是否可丢（本地演示数据可丢；任何真实数据不可丢，走备份/恢复与变更评审）。
2. 保留现场：`mongosh` 查看 `rs.conf()`/`rs.status()`；备份（如可连）。
3. 可接受重建时：`$COMPOSE down -v` 后重新 `up`（⚠ 删除所有本地业务数据）。
4. 不可丢数据时：不要盲目删卷；由 DBA 按 MongoDB 官方流程在新拓扑中恢复/重建副本集，再调整成员地址（必要时 `rs.reconfig` 维护窗口操作）。
- 本地不启用认证；**不要**将 `127.0.0.1` 端口映射改成 `0.0.0.0`，也不要把无认证的 Mongo 暴露到共享网络。生产使用托管/自建认证副本集 + TLS + 最小权限账号（见 [deployment.md](deployment.md)）。

### 4.2 迁移 CLI 与变更管理

```bash
# Compose：一次性 migrate 服务（api-server/worker 启动前自动完成）
$COMPOSE logs migrate
# 查看迁移状态（容器内，路径 /app）
$COMPOSE run --rm migrate python -m app.infra.migrate status
# 宿主机直跑
pwsh scripts/migrate.ps1
pwsh scripts/migrate.ps1 -MigrateArgs @('status')
```

- 迁移模块位于 `backend/migrations/versions/`；执行记录写入 Mongo `schema_migrations`；当前基线为 `0001_initial_indexes`（唯一索引与查询索引）。当前 migrations 由 `backend/app/infra/migrate.py` 加载，随镜像一起发布（`/app/backend/migrations`）。
- 迁移必须幂等、可重复执行；重复 `upgrade` 输出 `applied: (none)`。索引由迁移创建，API 启动时不隐式创建索引。
- **迁移前先备份**（§5）。升级顺序：备份 → 部署新镜像 → `migrate upgrade` → 启动新 API/worker → 验证 `/health/ready` 与关键接口。回滚应用镜像前确认旧版本与当前索引兼容（新增索引一般向后兼容；删除/重命名集合或字段不兼容时需单独的回滚脚本与评审）。
- `downgrade` 仅用于经评审的回滚（`python -m app.infra.migrate downgrade --to <version>`）；当前基线的 downgrade 会删除其创建的全部索引，**不要**在生产随意执行。
- 迁移失败时 `migrate` 退出非 0，`api-server`/`orchestrator-worker` 不会启动（Compose 依赖条件）；查看 `$COMPOSE logs migrate`，修复后重新 `up` 即可（幂等续跑）。

### 4.3 生产副本集要求（非本地 Compose）

- 至少 3 成员副本集或等价托管服务（如 Atlas/云数据库），启用认证、TLS、最小权限应用账号（读写业务库；迁移账号可单独授予建索引权限），开启备份/PITR；禁止使用本地无认证配置。
- 应用以 `MONGODB_URI` 注入连接串（含 `replicaSet` 与 TLS 参数），`MONGODB_DB_NAME` 指定库名；账号密码由密钥管理注入，不进入镜像/仓库/日志。
- 生产不在应用启动时自动跑迁移；由发布流水线执行一次 `migrate` 作业并等待成功（同一镜像、同一配置）。要求副本集承担读写与检查点持久化。
- 具体网络、账号、轮换与容量要求见 [deployment.md](deployment.md)。

## 5. 备份与恢复

### 5.1 备份对象与优先级

| 数据 | 是否需备份 | 说明 |
|---|---|---|
| MongoDB `alert_triage`（告警/事件/运行/证据/报告/通知/审计/会话/检查点/`schema_migrations`） | **必须** | 唯一权威业务数据；恢复目标是恢复业务与审计一致性 |
| Redis `redis-data` 卷 | 不需要 | 非权威缓存/限流；可随时清空，恢复后自动重建 |
| Git 仓库、`config/`、`fixtures/`、镜像与 lock 文件 | 随代码仓库/制品仓库版本化 | 配置与镜像版本需与备份时间点对应记录；密钥不随备份明文落盘，走密钥管理版本化 |
| 运行日志、Langfuse 追踪 | 按组织留存策略 | 不参与业务恢复正确性 |

- **Docker 命名卷不是备份**：`mongo-data` 只防容器重建/重启；`docker compose down -v`、宿主机磁盘损坏、误删仍会丢失数据。
- **本地/演示备份**（Compose 单节点）使用 `mongodump` 归档到容器 `/tmp` 再 `docker compose cp` 到宿主（避免 PowerShell 重定向破坏二进制）。备份目录放在仓库外或已被 `.gitignore` 忽略的 `tmp/backups/`，并设置访问权限。

```bash
COMPOSE="docker compose --env-file .env -f deploy/docker-compose.yml"
mkdir -p tmp/backups
STAMP=$(date -u +%Y%m%dT%H%M%SZ)

# 逻辑备份单个业务库（本地演示/演练）
$COMPOSE exec -T mongo mongodump --uri="mongodb://127.0.0.1:27017/?replicaSet=rs0" \
  --db=alert_triage --archive="/tmp/alert_triage-$STAMP.archive" --gzip
$COMPOSE cp "mongo:/tmp/alert_triage-$STAMP.archive" ./tmp/backups/
$COMPOSE exec -T mongo rm -f "/tmp/alert_triage-$STAMP.archive"
```

PowerShell 等价写法：

```powershell
$compose = @('compose', '--env-file', '.env', '-f', 'deploy/docker-compose.yml')
$stamp = (Get-Date).ToUniversalTime().ToString('yyyyMMddTHHmmssZ')
New-Item -ItemType Directory -Force -Path tmp/backups | Out-Null
docker @compose exec -T mongo mongodump --uri="mongodb://127.0.0.1:27017/?replicaSet=rs0" --db=alert_triage --archive="/tmp/alert_triage-$stamp.archive" --gzip
docker @compose cp "mongo:/tmp/alert_triage-$stamp.archive" "./tmp/backups/"
docker @compose exec -T mongo rm -f "/tmp/alert_triage-$stamp.archive"
```

- 需要整实例一致快照时可在维护窗口使用 `mongodump` 的 `--oplog`（不加 `--db`，会包含 `admin`/`config`/`local`）；它只提供一致性快照文件，不等于持续 PITR。
- **生产**：使用托管数据库的自动快照 + 时间点恢复（PITR），或自建副本集配合 `mongodump` 全量 + 持续 oplog 归档/文件系统快照；明确 RPO/RTO、保留期、加密（静态+传输）、异地/分离账号、备份完整性校验与定期恢复演练。MongoDB Community 不提供内置 PITR，需要自行设计 oplog 归档或使用云厂商能力；本仓库未提供自动备份脚本，也未验证任何生产 RPO/RTO。
- 备份命名带 UTC 时间戳；记录对应的应用镜像 digest、配置版本（git commit）、`schema_migrations` 版本。备份文件本身可能包含日志/代码摘录与用户信息（证据内容已脱敏，但仍按内部数据保护要求存储与访问控制）。

### 5.2 恢复演练步骤（Runbook）

> 目标：验证“备份可用 + 恢复后应用可用 + 关键不变量与审计一致”，而不只是 `mongorestore` 成功。
> 当前状态：**仓库交付前未在真实预发/生产执行过本演练**；本地可先按以下步骤演练命令与流程，阶段 5 上线门禁必须用真实备份在隔离环境执行并留存记录。
> 安全提示：阶段 1 虽为只读，但生产配置下 worker 可能触发飞书通知。演练应使用隔离库 + 测试/开发配置（关闭飞书）或不启动会发通知的 worker，避免对真实群发消息。

**准备**

1. 选定最近一次备份归档，记录其 UTC 时间、大小、校验和（如 `sha256sum`）、对应镜像/配置版本。
2. 选择一个**隔离恢复目标**：本地建议同一 Mongo 实例内的 `alert_triage_restore` 库（通过 `--nsFrom/--nsTo` 重映射，绝不覆盖线上 `alert_triage`）；更严格可用独立 Compose 项目/独立 Mongo 实例/独立卷。生产恢复到独立实例或隔离 namespace，禁止直接覆盖生产库。
3. 记录开始时间（UTC）与操作人；准备验证清单（下方）。

**步骤（本地 Compose 示例）**

```bash
COMPOSE="docker compose --env-file .env -f deploy/docker-compose.yml"
ARCHIVE="alert_triage-<STAMP>.archive"       # 替换为实际文件名
RESTORE_DB="alert_triage_restore"

# 1) 把归档送入 mongo 容器
$COMPOSE cp "./tmp/backups/$ARCHIVE" "mongo:/tmp/$ARCHIVE"

# 2) 恢复到隔离库（重映射 namespace；--drop 只影响目标隔离库中的同名集合）
$COMPOSE exec -T mongo mongorestore --uri="mongodb://127.0.0.1:27017/?replicaSet=rs0" \
  --archive="/tmp/$ARCHIVE" --gzip \
  --nsFrom='alert_triage.*' --nsTo="$RESTORE_DB.*" --drop

# 3) 结构/数量校验：集合、索引、关键集合计数、迁移记录
$COMPOSE exec -T mongo mongosh --quiet "mongodb://127.0.0.1:27017/$RESTORE_DB?replicaSet=rs0&directConnection=true" --eval '
const names = ["alerts","alert_payloads","incidents","workflow_runs","evidence","tool_invocations","reports","feedback","notifications","audit_logs","sessions","schema_migrations"];
const counts = {};
for (const n of names) counts[n] = db.getCollection(n).countDocuments({});
printjson(counts);
printjson({incident_indexes: db.incidents.getIndexes().map(i => i.name), migrations: db.schema_migrations.find().toArray().map(d => d._id)});
'
```

**验证清单（逐项记录结果）**

- [ ] `mongorestore` 0 failures；恢复后集合清单符合预期（`schema_migrations`、`checkpoints`/`checkpoint_writes` 若启用检查点也应存在）。
- [ ] 关键唯一索引存在：`alerts.ux_alerts_tenant_alert_key`、`incidents.ux_incidents_active_key`、`workflow_runs.ux_workflow_runs_tenant_dedupe`、`reports.ux_reports_tenant_run`、`notifications.ux_notifications_tenant_dedupe`、`sessions.ux_sessions_token_hash`。索引缺失说明备份/迁移不完整，需排查后再验收。
- [ ] 计数抽检：`incidents`、`reports`、`evidence`、`audit_logs` 与备份时间点的源库一致（允许备份后新增的差异，需说明窗口）；抽查 1–2 个事件：事件 → 报告 → 证据 → 时间线/审计链可追溯。
- [ ] `schema_migrations` 版本与目标应用版本兼容；应用启动后 `/health/ready` 返回 200。
- [ ] 用隔离配置启动一个临时 API（例如指向 `$RESTORE_DB`、`APP_ENV=development` 或测试配置、关闭飞书，不连接生产只读源），登录后能列出事件、打开报告/证据/时间线；不启动会发通知的生产 worker（或确认通知关闭/指向测试频道）。
- [ ] 检查未完成运行：`running` 且租约过期的运行可被接管；`queued` 不会因已有唯一 `dedupe_key` 而重复创建运行；通知/报告未重复生成（`dedupe_key` 唯一索引生效）。
- [ ] 审计/证据/已发布报告为只追加记录；恢复后未发现被覆盖/截断；恢复不会生成新的审批/执行入口（阶段 1 本就没有）。
- [ ] 记录 RTO（从开始恢复到应用校验通过的实际耗时）与 RPO（备份时间点到故障时间的数据窗口）；与约定的 RPO/RTO 对比，未达标则记录差距与整改项。**当前未定义正式 RPO/RTO 目标，也未实测；上线前由业务/运维负责人确认。**
- [ ] 演练记录归档：备份文件与校验和、恢复目标、操作人、起止时间、结果、异常、后续 action item。

**收尾**

```bash
# 删除隔离恢复库与容器内临时文件；原 alert_triage 不受影响
$COMPOSE exec -T mongo mongosh --quiet "mongodb://127.0.0.1:27017/$RESTORE_DB?replicaSet=rs0&directConnection=true" --eval 'db.dropDatabase()'
$COMPOSE exec -T mongo rm -f "/tmp/$ARCHIVE"
```

- 生产恢复后还需：重新指向正式配置与密钥（不把演练配置带入生产）、校验 OIDC 登录与权限范围、核对未完成运行/通知是否需要人工处理、更新事件记录并保留演练证据。
- 建议演练频率：上线前必须；此后至少每季度一次，以及每次迁移/重大配置变更或备份方案变更后；每次轮换备份介质/凭据后抽检可恢复性。

### 5.3 Redis 恢复（无需数据恢复）

- Redis 只保存 TTL 缓存、限流计数与短期协调状态；清空后业务数据、审计、报告、租约、检查点仍以 Mongo 为准。
- 故障处理：重启/重建 `redis` 容器即可；必要时 `$COMPOSE exec -T redis redis-cli -n 0 FLUSHDB`（仅在你确认只是清缓存时；本地 0 号库）。清空后可能短时限流窗口重置、工具缓存冷启动、`/health/ready` 可能短暂报 `degraded`（若实现如此），但不应丢失业务记录或产生重复调查（唯一索引与租约机制保证）。
- 切勿把 Redis 当作任务队列、租约或幂等键的权威存储，也不要为“恢复 Redis”而回滚 Mongo。

## 6. 故障处置

### 6.1 快速分诊表

| 现象 | 优先检查 | 处置要点 |
|---|---|---|
| 打开 `http://localhost:8080` 502/503 | `$COMPOSE ps`；`api-server` 是否 healthy；`$COMPOSE logs api-server`；`/health/ready` | 若 API healthy，检查 Nginx 日志与上游名 `api-server:8000`；API 重建后 nginx 会通过 Docker DNS 重新解析（`resolver 127.0.0.11 valid=10s`）；若长期 502 重启 frontend 并核对 compose 网络 |
| `api-server` unhealthy / ready 503 | Mongo 容器与副本集；`$COMPOSE logs mongo-init migrate api-server`；`MONGODB_URI`/`MONGODB_DB_NAME`；migrate 是否退出 0 | 修复 Mongo/迁移后 `$COMPOSE up -d`；不要绕过 migrate 直接启动；生产检查认证/TLS/网络策略 |
| `mongo-init` 退出非 0 / 超时 | `$COMPOSE logs mongo-init`；`rs.conf()`；是否复用旧卷；是否端口冲突 | 见 §4.1；本地可接受丢数据才 `down -v` 重建；真实数据走备份恢复/DBA 流程 |
| `migrate` 失败，api/worker 未启动 | `$COMPOSE logs migrate`；备份是否最新；索引冲突/权限 | 修复后重跑（幂等）；生产先备份；不要手工写入 `schema_migrations` 跳过失败迁移 |
| worker 不处理队列 | `$COMPOSE logs orchestrator-worker`；§2.3 的 queued/running 查询；Mongo/Redis 连通；模型配置 | 重启 worker；检查 `lease_expires_at` 与 `attempt`；确保至少一个 worker 存活；不要手工改状态/伪造报告；模型 401/429/超时按 provider 故障处理（有限重试后保留 `failed`，可重新发起调查/追问） |
| 运行长期 `running` 或重复处理 | 租约是否过期；`lease_owner`/`lease_epoch`；worker 日志；Mongo 时间/时钟 | 过期租约由其他 worker 接管；若确认 worker 卡死（非 DB 故障）重启；调查是否出现重复副作用（阶段 1 无写操作，通知有唯一 `dedupe_key`） |
| 报告 `evidence_insufficient` / `failed` | run 的 `stop_reason`/`error_code`/`error_message`；`tool_invocations` 里的 `failed`/`degraded`/`circuit_open`/`rate_limited`；`evidence` 的 `is_simulated`/`is_stale`/`degraded` | 工具失败按缺口处理，不编造证据；确认凭据/源可用性/超时/限流；报告校验失败会有限修复，仍失败则证据不足；若为模拟/过期证据，报告不得 `confirmed` |
| 工具持续降级/熔断 | `tool_invocations` 状态分布；MCP 源凭据/网络；Redis 是否可用；熔断配置 | 修复上游后等待熔断半开/恢复；Redis 故障时缓存/限流按配置降级（不阻断业务正确性）；`fixture.*` 仅非生产启用，生产不可用属预期 |
| 飞书通知失败/重复 | `$COMPOSE logs orchestrator-worker`；`notifications` 状态/`attempts`/`next_attempt_at`/`last_error`；飞书 webhook 与签名密钥；`FEISHU_*` | 报告已保存，通知失败不应回滚调查；修复凭据后由重试/重发流程处理；`dead_letter` 人工核查；不要手工创建重复通知（`dedupe_key` 唯一） |
| Redis 不可用 | `$COMPOSE ps redis`；`redis-cli ping`；`/health/ready` 是否 `degraded`（设计：不阻断就绪） | 重启 Redis/卷；可安全清空；业务正确性不依赖 Redis；若 API 实际因 Redis 不可用而 503，按缺陷记录并修复（设计契约是仅降级） |
| Langfuse 不可用 | `/health/ready` 是否仍 200；tracing 日志/错误；配置 | 阶段 1 追踪失败不得阻断调查/通知；生产要求配置 Langfuse，应恢复外部服务；不得因追踪失败重跑写操作（阶段 1 无写操作） |
| OIDC 登录循环/回调失败 | `OIDC_ISSUER`（必须 https）、`OIDC_CLIENT_ID/SECRET`、`OIDC_REDIRECT_URI` 是否与 IdP 注册完全一致；IdP 侧回调地址；服务器时钟；JWKS 可达；claims（roles/tenant）与 `policies/rbac.yaml` 映射 | 回调为 `<公网源>/api/v1/auth/oidc/callback`；修正配置后重启 API；查看 API 日志（不含密钥）；生产禁用 dev 登录，不接受绕过；阶段 1 未在真实 IdP 验收 |
| 登录后 401/403 或 CSRF 失败 | 会话 Cookie 是否发出（`Secure` 需 HTTPS；`SameSite=Lax`）；是否带 `X-CSRF-Token`；反向代理是否保留 Cookie/Host；用户角色与 `allowed_services` | 检查浏览器 Cookie 与响应头；HTTPS 终端的 `X-Forwarded-*` 需由边缘正确覆盖；权限不足属预期拒绝，不要用修改客户端角色绕过 |
| Webhook 返回 401/400 | `X-Alert-Timestamp` 时钟偏差（容差 `tolerance_seconds: 300`）；签名是否为 `sha256=hex(HMAC-SHA256(secret, "{timestamp}.{raw_body}"))`；原始 body 是否被代理改写；`ALERT_WEBHOOK_SECRET` 与发送端是否一致；source 是否存在且启用；字段映射 | 对齐时钟（NTP）、使用原始请求体计算签名；轮换 secret 时同步发送端；生产 HMAC secret 只从密钥管理注入；切勿为了排障关闭校验 |
| 告警重复建事件/重复调查 | 是否同一 source+fingerprint；`alerts`/`incidents`/`workflow_runs` 唯一索引是否存在；migrate 是否成功 | 修复迁移/索引；重复投递应为 200 duplicate；若唯一索引缺失属严重问题，先恢复迁移再排查；不要手工删除审计/报告 |
| 容器反复重启 | `docker compose ps`；`logs`；退出码；`APP_ENV` 与生产配置断言；缺失 env；文件权限 | 生产断言失败（如 `SESSION_COOKIE_SECURE=false`、fixture 开启、模型/Langfuse 缺配置）会拒绝启动——按提示补齐真实配置，不要关闭断言；本地检查 `.env` 与 `APP_CONFIG_DIR` |
| 磁盘/卷满 | `docker system df`；宿主磁盘；Mongo 数据增长 | 停止非必要写入；扩容卷/清理日志；备份后归档/按保留策略清理；不要直接删除 `mongo-data` 卷 |
| 怀疑密钥泄露/未授权访问 | 审计日志、访问日志、异常会话、Webhook 来源、镜像/仓库 | 立即轮换相关 secret（webhook、OIDC client secret、模型 key、飞书、DB 凭据）、禁用可疑 source/会话、保留证据、按组织安全事件流程处理；本地无认证 Mongo 不得暴露公网 |

### 6.2 应用配置/启动失败

- 生产配置断言在 `backend/app/settings.py` 中执行，常见拒绝原因：`APP_ENV=production` 但 `auth.mode != oidc`、OIDC 字段缺失或 issuer 非 https、`SESSION_COOKIE_SECURE=false`、`docs_enabled=true`、CORS/`FRONTEND_BASE_URL` 非 https、`MODEL_*` 缺失、Langfuse 未配置、`fixture_tools_enabled=true`、`redis.enabled=false`、飞书启用却缺 webhook/secret。它们都是**有意的安全门禁**：按 [deployment.md](deployment.md) 注入真实配置，不要改断言绕过。
- 本地若 `ALERT_WEBHOOK_SECRET` 为空，webhook 校验无法工作；`.env.example` 已提供本地占位值；生产必须注入长随机值，且不以 `dev-` 开头（生产断言会检测开发默认秘密）。
- 查看启动日志：`$COMPOSE logs --tail=200 api-server` / `orchestrator-worker`。

### 6.3 安全事件与密钥轮换（概览）

1. 隔离：停止受影响入口或撤销可疑凭据；保留日志/审计/现场（不要清理证据）。
2. 轮换：webhook secret（发送端与 `ALERT_WEBHOOK_SECRET` 同步，注意无重叠期，需协调切换窗口）、OIDC client secret、模型 API key、飞书 webhook/secret、Mongo/Redis 凭据；更新后滚动重启 API/worker。
3. 验证：旧凭据失效、新凭据可用；检查未授权数据访问/未授权通知/异常运行；阶段 1 没有写动作，但需确认没有被篡改的证据/报告/审计。
4. 复盘并更新本手册；真实生产事件还需通知安全/合规负责人。**仓库未提供自动化密钥轮换工具，也未做过真实轮换演练。**

## 7. 日志、指标与可观测性

### 7.1 日志

- 应用日志输出到 stdout/stderr（`APP_LOG_LEVEL` 控制级别）；生产配置 `app.log_json: true`（结构化 JSON 便于采集），开发为可读文本。Compose 使用 `json-file` 驱动并限制 `max-size=10m`、`max-file=3`（仅本地；生产必须接入集中日志平台并配置保留）。
- 常用命令：`$COMPOSE logs -f --tail=100 api-server orchestrator-worker`；`$COMPOSE logs --since 15m api-server`；`$COMPOSE logs migrate`。容器外日志在 Docker 数据目录，不要把它当长期审计存储。
- 关联字段：请求/追踪 ID（`X-Request-ID`、run 的 `trace_id`）、`incident_id`、`run_id`、`tenant_id`（视实际日志字段）。调查 `ToolInvocation`/`AuditLog` 记录在 Mongo，可按 `run_id`/`incident_id` 查询；不要把模型隐藏推理或原始敏感载荷写入日志。
- 证据/日志可能包含内部信息：访问日志、备份、追踪数据的权限与留存按组织数据保护要求执行；生产禁止打印密钥、Cookie、OIDC token、webhook secret。

### 7.2 指标与告警（现状与建议）

- 阶段 0–1 的**已交付可观测性**：`/health/live`、`/health/ready`、结构化日志、Mongo 中的运行/工具调用/证据/审计记录、可选 Langfuse 追踪。**本仓库没有提供 Prometheus `/metrics` 抓取端点、Grafana 看板、SLO 或自动告警规则**（即使依赖中锁定了 `prometheus-client`，接口契约也未定义该端点；不要假设它存在）。生产上线门禁要求补齐真实监控/告警（见 [deployment.md](deployment.md)）。
- 若后续增加指标，建议至少覆盖：请求量与 5xx 率/P95、`/health/ready` 结果、queued/running 运行数与最老 queued 年龄、运行失败率与原因、工具调用失败/降级/熔断/限流次数、通知积压与 dead_letter、Mongo 连接/磁盘/复制延迟、Redis 可用性、模型延迟/错误/Token（Langfuse）。
- 建议的运营告警阈值（**仅建议，尚未接入**，需按真实流量与 SLO 校准）：`/health/ready` 连续 2 分钟失败；worker 无日志/无心跳且 queued 持续增长 5 分钟；租约过期 running 数持续 >0 超过租约时长；5xx 比例或通知 dead_letter 突增；Mongo 磁盘 >80%；TLS 证书 30 天内到期；备份/恢复演练逾期的跟踪工单。
- 建议的容量与 SLO 指标（P95 报告延迟、可用性等）尚未定义和实测；不得在页面/汇报中把目标值（如 26%/93.5%）写成已取得成果。

### 7.3 审计与追溯

- `audit_logs`、`evidence`、已发布 `reports` 为只追加；普通应用接口不提供修改/删除。运维排查同样不应直接改写这些集合。
- 归档/清理按组织审计留存策略执行，并经负责人确认；本地 `down -v` 会全部删除（仅限演示数据）。
- 恢复后检查审计链与证据内容哈希是否自洽（`content_hash` 字段）；若发现不一致，按数据完整性事件处理，不要继续启动 worker 写新记录。

## 8. 已知限制与未验证项

**部署形态**

- `deploy/docker-compose.yml` 仅为本地/演示：Mongo 单节点、无认证、无 TLS；Redis 单实例；无高可用、无自动故障转移、无 WAF/限流网关、无零信任网络分段；`frontend` 的 nginx master 以 root 运行在容器内（worker 进程为 `nginx`）；未设置只读根文件系统（`read_only: true` 未启用；应用需 `/tmp` 可写，启用前请做完整回归）。
- 容器镜像只做本地构建；未配置镜像仓库推送、镜像签名、SBOM、漏洞扫描与依赖审计门禁（生产上线门禁要求补齐，见 deployment.md）。
- 本地 `.env` 会通过 `env_file` 注入 API/worker 容器；生产不要用 `.env` 文件/Compose 注入密钥，应由密钥管理/部署平台注入。

**真实环境集成（均未验收）**

- 真实监控告警源 + 真实 HMAC 密钥、真实只读 Git/Loki/Mongo/飞书源与只读账号、真实模型供应商、真实 Langfuse、真实企业 OIDC IdP、真实预发部署与安全/并发/故障演练均**尚未**完成；当前只有本地沙箱/夹具与单元测试证据。
- 未验证多实例 API/worker 并发、租约接管、进程崩溃恢复、模型/工具超时/限流、Redis/Langfuse 故障注入在真实网络下的表现（仅测试/设计覆盖）。
- 未进行负载/容量/长稳/安全渗透测试；未进行真实备份恢复演练；未定义正式 RPO/RTO/SLO。
- 备份：仓库无自动备份、校验、PITR 配置或定时演练任务；本手册给出的命令需在真实环境改写为对应托管/自建方案后才可用于生产。
- 未接入集中日志/指标/告警；`prometheus-client` 依赖不等同于已暴露指标。

**功能边界**

- 阶段 0–1 只读：无审批、无动作执行、无 action-worker、无 C3 多专家、无 Skill 生命周期、无经验库/评测中心（阶段 2+）。C3 请求返回 `out_of_scope` 属预期。
- 夹具工具、scripted 模型、dev 登录仅非生产启用；生产启动断言拒绝这些配置。生产真实集成未完成前，不得声称“已上线”或引用效果指标。
- 生产 `tracing.provider=langfuse` 是启动断言要求，但阶段 0–1 的 Langfuse 埋点完整性/脱敏效果未经真实环境验证。

**运行注意**

- `mongo-init` 假定成员地址 `mongo:27017`（Compose 服务名）；改变服务名/网络模式需同步 `MONGO_REPLICA_MEMBER` 与旧卷处理。
- nginx 的 `resolver 127.0.0.11` 与动态上游变量面向 Compose 网络；在 Kubernetes/其他编排中请改用对应 Ingress/Service 或静态 upstream，并确保 `/api/`、`/health/` 路由与 `X-Forwarded-*` 处理正确。
- worker 无 HTTP 健康探针；容器 `Up` 不代表处理正常，需按 §2.3 检查队列与日志。

---

相关文档：[deployment.md](deployment.md)（环境分层、构建/部署/回滚、TLS/OIDC/密钥/只读账号、上线门禁）· [README.md](../README.md)（快速开始与范围）· [implementation-design.md](implementation-design.md)（实现约束与真实环境边界）。
