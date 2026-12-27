# scripts/ — 本地开发辅助脚本

面向本地开发/演示的 PowerShell（Windows PowerShell 5.1+ / PowerShell 7+）与 Python 辅助脚本。**不依赖 `make`**，不写死机器绝对路径（路径从脚本位置推导），全部可重复执行。它们只用于本地开发，不用于生产部署。

> 生产方式、环境分层与上线门禁见 [docs/deployment.md](../docs/deployment.md)；健康检查、备份恢复、故障处置见 [docs/operations.md](../docs/operations.md)。

## 前置条件

- Python 3.12（`python` 在 PATH 中；`bootstrap.ps1` 会创建 `.venv`）
- Node.js 22 + npm（构建/运行前端）
- Docker Desktop / Docker Engine + Compose 插件（仅 `infra.ps1` 与 Compose 全栈需要）
- 首次使用：`pwsh scripts/bootstrap.ps1`（生成 `.env`、装依赖；幂等）

> 如果 Windows 执行策略阻止 `.ps1`：可在当前会话执行 `Set-ExecutionPolicy -Scope Process -ExecutionPolicy Bypass`，或 `pwsh -ExecutionPolicy Bypass -File scripts\bootstrap.ps1`。脚本本身为 ASCII，兼容 Windows PowerShell 5.1。

## 脚本一览

| 脚本 | 作用 | 常用命令 |
|---|---|---|
| `bootstrap.ps1` | 复制 `.env.example` → `.env`（不覆盖已有文件）、创建 `.venv`、安装 `requirements-dev.lock`（缺失时回退 `requirements-dev.in`）、`npm ci` | `pwsh scripts/bootstrap.ps1`；`-SkipFrontend`、`-SkipBackend`、`-ResetEnv`（先备份旧 `.env`）、`-ForceFrontend` |
| `test.ps1` | 与 CI 一致的质量门禁：`ruff check backend scripts`、`ruff format --check backend scripts`、`pytest`（`APP_ENV=test`）、前端 `eslint` + `vitest run` + `tsc && vite build` | `pwsh scripts/test.ps1`；`-Scope backend\|frontend\|all`、`-SkipLint`、`-PytestArgs @('-q')` |
| `infra.ps1` | 用 Compose 只启动本地 `mongo` + `redis`，等待健康并运行幂等 `mongo-init`；供宿主机直跑 API/worker 使用 | `pwsh scripts/infra.ps1 up`、`status`、`down`（卷保留） |
| `migrate.ps1` | 应用 MongoDB 索引/版本迁移（`python -m app.infra.migrate upgrade`，幂等） | `pwsh scripts/migrate.ps1`；`-MigrateArgs @('status')` |
| `run-api.ps1` | 宿主机运行 FastAPI（`uvicorn app.main:app`），默认 `127.0.0.1:8000` | `pwsh scripts/run-api.ps1`；`-Port 8001 -Reload` |
| `run-worker.ps1` | 宿主机运行 `python -m app.workers.orchestrator` | `pwsh scripts/run-worker.ps1` |
| `run-frontend.ps1` | 宿主机运行 Vite 开发服务器（`http://127.0.0.1:5173`，`/api` 代理到 8000） | `pwsh scripts/run-frontend.ps1`；`-Port 5174` |
| `send_test_alert.py` | 本地演示：按真实 HMAC 方案签名并 POST 一条规范告警到 `/api/v1/webhooks/alerts/order-monitor` | `.venv/Scripts/python.exe scripts/send_test_alert.py --base-url http://127.0.0.1:8080` |
| `common.ps1` | 被其它 `.ps1` 点源加载的公共函数（不要直接运行） | — |

## 推荐流程 A：Docker Compose 全栈（最简单）

```powershell
pwsh scripts/bootstrap.ps1
docker compose --env-file .env -f deploy/docker-compose.yml up -d --build
docker compose --env-file .env -f deploy/docker-compose.yml ps
# 打开 http://localhost:8080 （开发环境用 dev 登录选择用户）
# 发一条本地演示告警（经 Nginx 同源入口；需 API/worker healthy）
.venv/Scripts/python.exe scripts/send_test_alert.py --base-url http://127.0.0.1:8080
# 停止并保留数据卷
docker compose --env-file .env -f deploy/docker-compose.yml down
```

- 首次 `up` 会依次启动 `mongo → mongo-init → migrate → api-server/orchestrator-worker → frontend`。
- `docker compose ... ps` 中 `mongo-init`、`migrate` 应为 `Exited (0)`；`api-server`、`mongo`、`redis`、`frontend` 为 healthy。
- 重复发送同一 `fingerprint` 的告警应得到 `200`（duplicate），不重复建事件/调查；加 `--unique` 可新建指纹。

## 推荐流程 B：宿主机直跑（改代码热更新）

需要本机 Docker 仅用于 Mongo/Redis，API/worker/Vite 在宿主机运行：

```powershell
# 终端 1：准备 + 数据服务 + 迁移
pwsh scripts/bootstrap.ps1
pwsh scripts/infra.ps1 up
pwsh scripts/migrate.ps1

# 终端 2：API（http://127.0.0.1:8000）
pwsh scripts/run-api.ps1

# 终端 3：worker
pwsh scripts/run-worker.ps1

# 终端 4：前端（http://127.0.0.1:5173）
pwsh scripts/run-frontend.ps1

# 终端 5：发演示告警（宿主机直连 API）
.venv/Scripts/python.exe scripts/send_test_alert.py --base-url http://127.0.0.1:8000
```

- 环境：`scripts/run-*.ps1` 会设置 `APP_CONFIG_DIR=<repo>/config`、`PYTHONPATH=<repo>/backend`、`PYTHONUTF8=1`；后端在非生产环境读取仓库根 `.env`；`APP_ENV` 默认 `development`（来自 `.env`）。
- 首次/换数据库后需要 `scripts/migrate.ps1`（API 启动不会隐式建索引）。
- 停止：各终端 `Ctrl+C`；`pwsh scripts/infra.ps1 down` 停止本地 Mongo/Redis（卷保留；`down -v` 会删除数据，慎用）。
- 端口冲突：`run-api.ps1 -Port 8001` 后需同步前端 Vite 代理目标（见 `frontend/vite.config.*`）；Mongo/Redis 宿主端口用 `.env` 的 `MONGO_HOST_PORT`/`REDIS_HOST_PORT` 调整并同步 `MONGODB_URI`/`REDIS_URL`。

## 测试

```powershell
pwsh scripts/test.ps1                         # 后端 + 前端全部（等同 CI 本地版）
pwsh scripts/test.ps1 -Scope backend          # ruff + pytest
pwsh scripts/test.ps1 -Scope frontend         # eslint + vitest + tsc/vite build
pwsh scripts/test.ps1 -Scope backend -PytestArgs @('-m', 'not mongo_integration')
```

- 需要真实 Mongo/Redis 的集成测试默认按标记跳过；启用方式见 `backend/tests/conftest.py` 与 [docs/deployment.md](../docs/deployment.md)。
- `test.ps1` 使用 `.venv`（先 `bootstrap.ps1`）；若无 `.venv` 会回退到 PATH 上的 `python`。
- CI 里等价命令：`ruff check backend scripts`、`ruff format --check backend scripts`、`pytest`（`APP_ENV=test`）、`npm run lint`、`npm test`、`npm run build`。

## send_test_alert.py 参数

| 参数 | 默认值 | 说明 |
|---|---|---|
| `--base-url` | `http://127.0.0.1:8000`（或环境变量 `ALERT_DEMO_BASE_URL`） | Compose 全栈用 `http://127.0.0.1:8080`（经 Nginx）；宿主机直跑用 `http://127.0.0.1:8000` |
| `--source` | `order-monitor` | `config/alert_sources.yaml` 中配置的 source 名 |
| `--secret` / `--dotenv` | 环境变量 `ALERT_WEBHOOK_SECRET` → 仓库根 `.env` | 脚本不会打印 secret；不以 `dev-` 开头的值才接受（生产断言约定） |
| `--service` / `--environment` / `--severity` / `--status` | `order-service` / `development` / `high` / `firing` | 规范告警字段；`environment` 需在 source 的 `allowed_environments` 内 |
| `--fingerprint` | `local-demo-order-service-latency` | 幂等键；相同指纹重复发送应得 200 duplicate；`--unique` 追加时间戳创建新事件 |
| `--title` / `--description` / `--alert-name` | 本地演示文案 | 可自定义 |
| `--starts-at` | 当前 UTC 时间 | ISO-8601，例如 `2026-01-01T00:00:00Z` |
| `--dry-run` | 关 | 仅打印 URL、签名头与 JSON 载荷，不发送 |
| `--timeout` | `10` | HTTP 超时秒数 |

签名方案与 `backend` 的 Webhook 校验一致：`X-Alert-Timestamp`（Unix 秒）+ `X-Alert-Signature: sha256=<hex(HMAC-SHA256(secret, "{timestamp}.{raw_body}"))>`。该脚本只用于本地演示，**不要**指向生产环境或把生产 secret 放进本地 `.env`。

## 常见问题

- **`bootstrap.ps1` 报 requirements-dev.lock 不存在**：仓库应有锁文件；若缺失说明尚未生成，脚本会回退到未锁定的 `requirements-dev.in`（仅本地临时可用；CI 需要 lock）。
- **`infra.ps1 up` 失败**：确认 Docker 已启动且 `.env` 存在；若 `mongo-init` 超时，通常是旧的 `mongo-data` 卷与当前 `rs0`/`mongo:27017` 不匹配，见 [docs/operations.md](../docs/operations.md) §4.1（本地数据可丢才可 `down -v`）。
- **`run-api.ps1` 启动即失败**：先跑 `migrate.ps1`、确认 `infra.ps1 up` 成功；检查 `.env` 的 `MONGODB_URI`/`ALERT_WEBHOOK_SECRET`；看终端错误（生产断言类错误只会在 `APP_ENV=production` 出现）。
- **端口占用**：`MONGODB_URI` 默认 27017、Redis 6379、API 8000、Vite 5173、Compose 前端 8080；按上文调整或停止冲突进程。
- **中文输出乱码（旧版 Windows 终端）**：`run-*.ps1` 已设置 `PYTHONUTF8=1`；直接运行 `send_test_alert.py` 时终端可先执行 `chcp 65001` 或 `$env:PYTHONUTF8='1'`。

## 明确不在脚本范围

- 不部署生产、不管理镜像仓库/密钥、不自动备份或恢复生产 Mongo（见 [docs/deployment.md](../docs/deployment.md)、[docs/operations.md](../docs/operations.md)）。
- 不执行任何修复/审批/写操作；阶段 0–1 无此类能力。
