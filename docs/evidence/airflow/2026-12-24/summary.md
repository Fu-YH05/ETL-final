# Airflow 全量重放验证（2026-12-24）

> **后续发现：** 本次重放后进一步对 `confidence` / `evidence` / `rule_version` 对账，发现 26 条高置信度商品关联被低置信度合并结果覆盖（映射集合本身仍一致）。修复后的全新副本完整重放见 [../2026-12-24-r2/](../2026-12-24-r2/)。本目录保留为问题证据。

## 运行信息

- DAG：`amazon_movies_full_replay`
- Run ID：`manual__2026-12-24T04:39:18+00:00`
- 状态：`success`
- 任务：15/15 `success`
- 开始：2026-12-24T04:39:18 UTC
- 结束：2026-12-24T05:13:27 UTC
- 总耗时：约 34 分钟

本次是在 P0 收尾修复后，**全新创建** `etl_airflow_replay` 并完整重跑，不是上一次副本的继续运行。

## 隔离方式

```text
ETL_DATABASE_OVERRIDE=etl_airflow_replay
```

新副本从生产 `etl` 的 `public` schema 恢复，恢复后计数：

```text
raw_review=7,911,684
product_edition=253,059
product_movie=21,236
movie=19,948
etl_run=206
```

运行结束：

```text
production etl_run=206（未新增）
replay etl_run=211（新增 5 条 ETL 运行记录）
production raw_review=7,911,684
replay raw_review=7,911,684
```

生产 `etl` 数据库未写入。详见 [isolation.json](isolation.json)。

## 任务耗时

| 任务 | 状态 | 耗时（秒） |
|---|---|---:|
| env_check | success | 0.503 |
| migrate_check | success | 1.100 |
| raw_hash_verify | success | 59.327 |
| load_reviews | success | 174.494 |
| count_reconciliation | success | 25.551 |
| product_list | success | 1.272 |
| classify_products | success | 18.446 |
| dedupe_reviews | success | 967.419 |
| generate_candidates | success | 464.682 |
| merge_movies | success | 13.486 |
| merge_people | success | 2.762 |
| select_fields | success | 175.103 |
| lineage_report | success | 1.448 |
| quality_gate | success | 126.402 |
| run_summary | success | 0.954 |

## 关联与对账

- 有效商品映射：正式库 16,433 条、重放库 16,433 条，对称差 **0**；
- 有效电影实体：两库均 15,063；
- 3 个此前退化的 ASIN 均为 active canonical movie：
  - `B00005JPS8` → Iron Man / active
  - `079283965X` → Tomorrow Never Dies / active
  - `0792842731` → Tomorrow Never Dies / active
- `merge_movies` 重放报告：`executed_count=26`、`demoted_count=0`、`protected=0`；
- 合并决策：merge 1,577、needs_review 358、no_merge 0。

`protected=0` 说明本轮没有触发保护回退；候选 upsert 保留高分证据、`boxset_like` 修复和逐 ASIN 保护逻辑已生效，未再出现 active→needs_review 退化。

## 证据

- [dag_run.json](dag_run.json)
- [task_instances.json](task_instances.json)
- [task_instances.csv](task_instances.csv)
- [etl_run.json](etl_run.json)
- [isolation.json](isolation.json)
- [movie_merge_report.json](movie_merge_report.json)
- [task_tree.txt](task_tree.txt)
- `logs/`：15 个任务日志
