# Airflow 同规则幂等性验证（2026-12-24-idempotency）

## 运行信息

- DAG：`amazon_movies_full_replay`
- Run ID：`manual__2026-12-24T10:19:23+00:00`
- 状态：`success`
- 任务：15/15 `success`
- 开始：2026-12-24T10:19:24 UTC
- 结束：2026-12-24T11:17:24 UTC
- 总耗时：约 58 分钟

本次不重新从生产库复制，而是在 r2 完成后的同一个 `etl_airflow_replay` 数据库上再次执行相同 DAG。执行前应用了 `classify_products` 分类稳定性修复，基线为 `docs/evidence/idempotency/2026-12-24/s1.json`。

## 隔离与计数

```text
ETL_DATABASE_OVERRIDE=etl_airflow_replay
production etl_run=206（未新增）
replay etl_run=221（新增 5 条）
raw_review=7,911,684
review_mapping=7,911,684
product_edition=253,059
product_movie=21,236
movie=19,948
```

详见 [isolation.json](isolation.json)。

## 任务耗时

| 任务 | 状态 | 耗时（秒） |
|---|---|---:|
| env_check | success | 0.706 |
| migrate_check | success | 1.260 |
| raw_hash_verify | success | 32.193 |
| load_reviews | success | 154.814 |
| count_reconciliation | success | 3.068 |
| product_list | success | 1.952 |
| classify_products | success | 20.550 |
| dedupe_reviews | success | 2041.445 |
| generate_candidates | success | 617.216 |
| merge_movies | success | 34.584 |
| merge_people | success | 4.317 |
| select_fields | success | 457.370 |
| lineage_report | success | 2.033 |
| quality_gate | success | 88.118 |
| run_summary | success | 1.228 |

## 幂等性结果

S1（r2 完成后）与 S2（本次同规则执行后）的 9 张业务表完全一致：

| 业务表 | S1 计数 | S2 计数 | 结果 |
|---|---:|---:|---|
| product_edition | 253,059 | 253,059 | 一致 |
| product_movie | 21,236 | 21,236 | 一致 |
| movie | 19,948 | 19,948 | 一致 |
| external_work_candidate | 22,068 | 22,068 | 一致 |
| merge_decision | 1,585 | 1,585 | 一致 |
| merge_mapping（active） | 176 | 176 | 一致 |
| field_selection（current） | 75,323 | 75,323 | 一致 |
| raw_review | 7,911,684 | 7,911,684 | 一致 |
| review_mapping | 7,911,684 | 7,911,684 | 一致 |

`s2.compare.json`：`identical=true`、`differences=[]`。

关键业务结果：

- `classify_products`：`confirmed_by_imdb.movie=41`、`distribution={movie:41, non_movie:3, pending:508, series:24}`，与 S1 一致；
- `merge_movies`：`executed_count=0`、`demoted_count=0`、`protected=0`，决策仍为 merge 1,577 / needs_review 358 / no_merge 0；
- 运行 ID、时间戳、`etl_run`、全量历史映射和全量 `field_selection` 等审计/历史计数不计入业务相等性比较。

## 第一次同规则执行发现的问题

在分类修复前，运行 `manual__2026-12-24T09:10:23+00:00` 发现 S1 与 S2 只有 `product_edition` 不一致：26 个 pending+active 商品被 `classify_products` 重新分类为 movie（`confirmed_by_imdb` 从 41 变为 67）。修复为 `movie-merge-v2` 不参与产品分类确认后，业务状态恢复与 S1 完全一致，再执行本次运行得到 `identical=true`。

完整对比和修复说明见 [docs/evidence/idempotency/2026-12-24](../../idempotency/2026-12-24/) 与 [pending-active-boundary.md](../../coverage/2026-12-24/pending-active-boundary.md)。

## 证据

- [dag_run.json](dag_run.json)
- [task_instances.json](task_instances.json)
- [task_instances.csv](task_instances.csv)
- [etl_run.json](etl_run.json)
- [isolation.json](isolation.json)
- [movie_merge_report.json](movie_merge_report.json)
- [task_tree.txt](task_tree.txt)
- `logs/`：15 个任务日志
