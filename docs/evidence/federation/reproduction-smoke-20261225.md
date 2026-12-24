# 集群复现脚本实际试跑（2026-12-25）

这是修复复现工具后的单轮功能验证，不是正式性能实验，不能替代 `v3-cluster-5x.json` 的五轮归档结果。

## 运行

- 从当前独立集成目录 `F:\ETL\.tmp_v3_review` 直接执行 `run_cluster_5x.ps1`。
- 脚本通过 `ProjectName=etl` 的 Docker Compose 标签自动找到 client 容器，并根据 bind mount 自动解析容器内仓库目录为 `/opt/etl/.tmp_v3_review`。
- 使用标准 client 容器模式，`ExecutorCores=3`、`Repeats=1`，结果文件和运行元数据写入独立文件名，没有覆盖归档的五轮摘要。
- 运行前检查了 PostgreSQL 快照 `bulk_release_v3`、`warehouse.federation` 模块、2 个在线 worker 和 0 已用核心；运行后恢复工作台。

## 结果

- 6 个用例全部 `accepted=true`，24 个结果组、24 个单轮样本。
- PostgreSQL 独立复算 `all_passed=true`、`passed_groups=24/24`、`validation_errors=[]`。
- 自动生成的元数据 `execution_mode` 为 `client container -> Spark Standalone executors (client mode)`；摘要中的 launcher 字段来自该元数据，不再固定为 Java launcher。
- 元数据 `app_id=null`（脚本未在应用退出前捕获 Spark application id，已明确记录）。

## 证据文件

- [原始单轮结果](reproduction-smoke-20261225.json)
- [自动生成的元数据](reproduction-smoke-20261225.metadata.json)
- [独立复算报告](independent-oracle-reproduction-smoke-20261225.json)
- [按元数据生成的统计摘要](reproduction-smoke-20261225-summary.json)

说明：试跑使用 `d5a5bff` 加本轮未提交的复现工具修复；归档元数据中的 `source_commit` 记录的是运行时的 HEAD。
