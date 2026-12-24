# Airflow 全量重放验证（2026-12-23）

## 运行信息

- DAG：`amazon_movies_full_replay`
- Run ID：`manual__2026-12-23T09:23:32+00:00`
- 状态：`success`
- 任务：15/15 `success`
- 开始：2026-12-23T09:23:32 UTC
- 结束：2026-12-23T10:31:46 UTC
- 总耗时：约 68 分钟

## 隔离方式

本次运行没有写入生产 `etl` 数据库。Airflow 容器设置：

```text
ETL_DATABASE_OVERRIDE=etl_airflow_replay
```

`etl.local_db.dsn()` 在所有模块中优先使用该覆盖值，因此 DAG 中 `--database etl` 的逻辑参数和 `dsn('etl')` 都实际连接到独立数据库 `etl_airflow_replay`。该数据库是生产 `etl` 的 `public` schema 副本，包含 7,911,684 条 `raw_review`、7,911,684 条 `review_mapping`、253,059 个 `product_edition`。

运行期间：

- 独立数据库 `etl_airflow_replay` 新增了 `load_compact_reviews`、`dedupe_reviews`、`merge_movies`、`merge_people`、`select_fields` 等运行记录；
- 生产 `etl` 数据库在 2026-12-23 09:20 UTC 之后没有新增 `etl_run` 记录；
- 生产 `etl` 的 `raw_review` 仍为 7,911,684 行。

详见 [isolation.json](isolation.json) 和 [etl_run.json](etl_run.json)。

## 任务顺序与耗时

| 顺序 | 任务 | 状态 | 耗时 |
|---:|---|---|---:|
| 1 | env_check | success | 0.75 s |
| 2 | migrate_check | success | 1.38 s |
| 3 | raw_hash_verify | success | 39.32 s |
| 4 | load_reviews | success | 173.28 s |
| 5 | count_reconciliation | success | 33.95 s |
| 6 | product_list | success | 1.69 s |
| 7 | classify_products | success | 20.77 s |
| 8 | dedupe_reviews | success | 2,429.38 s（40 分 29 秒） |
| 9 | generate_candidates | success | 670.59 s（11 分 11 秒） |
| 10 | merge_movies | success | 31.02 s |
| 11 | merge_people | success | 5.07 s |
| 12 | select_fields | success | 400.41 s（6 分 40 秒） |
| 13 | lineage_report | success | 2.48 s |
| 14 | quality_gate | success | 261.79 s（4 分 22 秒） |
| 15 | run_summary | success | 1.55 s |

关键修复点已在实际调度中验证：

```text
load_reviews -> count_reconciliation -> product_list
  -> classify_products -> dedupe_reviews -> generate_candidates
  -> merge_movies -> merge_people -> select_fields
  -> lineage_report -> quality_gate -> run_summary
```

`classify_products` 不再与 `load_reviews` 并发；`dedupe_reviews` 在装载和分类完成之后执行，并在 `generate_candidates` 之前完成。

## 关键日志

- `dedupe_reviews` 输出：`raw=7,911,684`、`logical=7,895,824`、`duplicates=15,860`、`dup_rate=0.002005`、`status=success`。
- `run_summary` 输出：`dedupe_reviews`、`merge_movies`、`merge_people`、`select_fields` 均为 `success`，并带有同一个 `orchestrator_run_id`。
- 15 个任务日志位于 `logs/task_id=*/attempt=1.log`。
- 调度依赖树见 [task_tree.txt](task_tree.txt)。
- Airflow 元数据见 [dag_run.json](dag_run.json)、[task_instances.json](task_instances.json)、[task_instances.csv](task_instances.csv)。

## 结论

修复后的 full replay DAG 已在独立数据库副本上实际运行成功：15/15 任务成功，顺序符合修复后的依赖链，生产 `etl` 数据库未被写入。该记录可以作为“Airflow 实际加载、调度和全量数据执行”的验证证据。

## 后续核对（2026-12-23）

与正式库比较发现 3 个 ASIN（B00005JPS8、079283965X、0792842731）在重放副本中从 active 关联退化到 needs_review。根因是 `boxset_like` 把 “Limited Edition Gift Pack” 误判为 boxset，以及 `movie-merge-v2` 撤销已有高置信 active 关联。已修复并做定向重跑：`demoted_count=0`，3 个 ASIN 均回到 active canonical movie。详见 [replay-association-summary.md](../../coverage/2026-12-23/replay-association-summary.md)。

2026-12-24 已在全新 `etl_airflow_replay` 副本上再次完整重跑，15/15 任务成功，约 34 分钟，`demoted_count=0`，正式库与重放库各 16,433 条 active 商品映射对称差 0。见 [docs/evidence/airflow/2026-12-24](../2026-12-24/)。
