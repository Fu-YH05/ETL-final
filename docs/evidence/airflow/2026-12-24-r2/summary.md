# Airflow 全量重放验证（2026-12-24-r2，高置信度映射修复后）

## 运行信息

- DAG：`amazon_movies_full_replay`
- Run ID：`manual__2026-12-24T06:06:02+00:00`
- 状态：`success`
- 任务：15/15 `success`
- 开始：2026-12-24T06:06:02 UTC
- 结束：2026-12-24T06:39:22 UTC
- 总耗时：约 33 分 20 秒

本次是在修复“普通 merge 分支覆盖高置信度 `product_movie`”后，从生产库 `public` schema 全新创建的 `etl_airflow_replay` 副本上再次完整重放。

## 隔离

```text
ETL_DATABASE_OVERRIDE=etl_airflow_replay
```

运行结束：

```text
production etl_run=206（未新增）
replay etl_run=211（新增 5 条）
production raw_review=7,911,684
replay raw_review=7,911,684
production product_movie=21,236
replay product_movie=21,236
production movie=19,948
replay movie=19,948
```

详见 [isolation.json](isolation.json)。

## 任务耗时

| 任务 | 状态 | 耗时（秒） |
|---|---|---:|
| env_check | success | 0.720 |
| migrate_check | success | 1.403 |
| raw_hash_verify | success | 50.600 |
| load_reviews | success | 184.210 |
| count_reconciliation | success | 28.241 |
| product_list | success | 1.992 |
| classify_products | success | 21.783 |
| dedupe_reviews | success | 856.558 |
| generate_candidates | success | 500.187 |
| merge_movies | success | 15.976 |
| merge_people | success | 3.778 |
| select_fields | success | 214.070 |
| lineage_report | success | 1.651 |
| quality_gate | success | 96.428 |
| run_summary | success | 4.594 |

## 对账结果

- Active 商品映射：两库各 16,433 条，集合对称差 **0**；
- Active 商品映射的 `confidence` / `rule_version` / `evidence` 对称差 **0**；
- 3 个历史 ASIN（`B00005JPS8`、`079283965X`、`0792842731`）均为 active canonical movie；
- 26 条此前退化的 ASIN 均保留正式库原置信度、原规则、原证据：
  - `B0006IIPIK` 0.97；
  - `B00006ADEM` 0.97；
  - `0790731010` 0.97；
  - 其余 23 条见 [product-movie-confidence-diff-before.json](../../coverage/2026-12-24/product-movie-confidence-diff-before.json)；
- `merge_movies` 报告：`executed_count=26`、`demoted_count=0`、`protected=0`；
- 合并决策：merge 1,577、needs_review 358、no_merge 0。

修复后差异为 **0**，见 [product-movie-confidence-diff-after.json](../../coverage/2026-12-24/product-movie-confidence-diff-after.json)。

## 证据

- [dag_run.json](dag_run.json)
- [task_instances.json](task_instances.json)
- [task_instances.csv](task_instances.csv)
- [etl_run.json](etl_run.json)
- [isolation.json](isolation.json)
- [movie_merge_report.json](movie_merge_report.json)
- [task_tree.txt](task_tree.txt)
- `logs/`：15 个任务日志

同规则幂等性验证（在同一 r2 数据库上再次完整执行）见 [docs/evidence/airflow/2026-12-24-idempotency](../2026-12-24-idempotency/) 与 [docs/evidence/idempotency/2026-12-24](../../idempotency/2026-12-24/)。
