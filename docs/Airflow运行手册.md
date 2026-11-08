# Airflow 运行手册（答辩用）

## 架构

- **元数据库**：宿主 PostgreSQL（55432）上的独立 `airflow` 库/角色（`host.docker.internal` 通路，pg_hba 仅授权 `airflow@192.168.184.1/32`）。不额外跑 postgres 容器。
- **主库**：同服务器上的 `etl` 库（compact-006），ETL 任务经 `ETL_DSN` 环境变量连接（密码不进仓库，启动 shell 注入）。
- **镜像**：`etl-airflow:2.10.5`（`apache/airflow:2.10.5-python3.12` + psycopg 3.3.7），Dockerfile 在 `docker/airflow/`。
- **Docker 数据**：位于 `F:\DockerData\wsl-live`（`%LOCALAPPDATA%\Docker\wsl` 是到 F 盘的目录联接；Docker Desktop 的 DataFolder 设置键实测被忽略，联接是生效方案）。

## 启动顺序

复制 `.env.example` 为 `.env`，填写 ETL、Airflow 元数据库和管理员凭据，然后执行：

```powershell
docker compose --env-file .env -f docker-compose.airflow.yml up -d
```

Web UI：http://localhost:8080。用户名和密码取自本机 `.env`；DAG 默认暂停，触发前先 Unpause。

## 两条 DAG

| DAG | 触发 | 任务链 | 用途 |
|---|---|---|---|
| `amazon_movies_enrichment` | 手动 | 数据库健康 → 迁移 → 增量证据导入（`data/incoming/`，校验快照哈希并幂等装载）→ IMDb 候选 → 电影合并 → 人物合并 → 字段选择 → 血缘 → **只读质量门**（17 项）→ 运行摘要 | 日常增量 |
| `amazon_movies_full_replay` | 手动 | 环境/磁盘 → 迁移 → **固定清单流式哈希校验** → 全量评论可恢复复跑 → 官方三项数量精确对账 → 完整产品状态总账 → IMDb 候选 → 合并链 → 质量门 → 摘要 | 全量复跑、恢复和演示；不清空生产库 |

增量批次格式见 `config/incoming_evidence.example.json`。快照须放在 `data/` 下；导入器会重新计算正文哈希和页面状态，不能用清单中的成功标记绕过验证页识别。

设计要点：`max_active_runs=1`；任务间不传数据（仅经环境变量传 `dag_run.run_id`，写入 `etl_run.counters.orchestrator_run_id` 与报告子目录）；写模块幂等且单事务，失败重试一次；质量门只读零副作用。

## 已验证结果（2026-11-06）

- 增量 DAG：**10/10 任务成功**（run_id `manual__2026-11-05T18:43:24+00:00`，merge 链各模块耗时 <2s，implementation_version=compact-006 全链路一致）。
- 旧 ID `amazon_movies_full_rebuild` 的历史验证：**13/13 任务成功**（含 3.32GB 原始文件流式 SHA-256、断点续装、对账）。审计后已准确改名为 `amazon_movies_full_replay`；原历史日志保留，不改写运行事实。
- 最终代码复跑结果：增量 DAG **11/11**、全量复跑 DAG **15/15**、空库验收 DAG **20/20**；生产验收 `verify_merge_select` **36/36**、只读质量门 **17/17**、单元测试 **65/65**。数据不变量未被破坏。
- 证据材料：`data/audit/airflow/2026-11-06/`（两条 DAG 的 dot 图、dag_runs.csv、task_instances.csv、27 份任务日志）。

## 环境注意事项

- docker.io 在本网络存在 DNS 污染（间歇性），拉取失败时重试即可；基础镜像已缓存于本地，DAG 运行不再需要网络。
- 宿主 PostgreSQL 需保持运行（当前为受控会话托管；建议管理员终端 `pg_ctl -D F:/ETL/.local/pgdata register -N ETLPostgres -o "-p 55432 -h 127.0.0.1,192.168.184.1 -k F:/ETL/.local"` 注册为服务）。
- 爬虫类任务应放入独立 `crawler_pool`（slots=1），不与实体处理并发（Airflow UI → Admin → Pools）。
