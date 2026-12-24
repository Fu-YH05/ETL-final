# 3 个 ASIN 重放关联退化：核实与修复（2026-12-23）

## 发现

比较正式库 `etl` 与 Airflow 重放副本 `etl_airflow_replay` 的 `product_movie`，发现 3 个 ASIN 从 active 电影退化到 `needs_review`：

| ASIN | 正式库关联 | 重放副本关联 |
|---|---|---|
| B00005JPS8 | Iron Man / active / 1.00 | Iron Man (Ultimate 2 Disc Edition) / needs_review / 0.30 |
| 079283965X | Tomorrow Never Dies / active / 0.97 | Tomorrow Never Dies (Limited Edition Gift Pack) [VHS] / needs_review / 0.30 |
| 0792842731 | Tomorrow Never Dies / active / 0.97 | Tomorrow Never Dies [VHS] / needs_review / 0.30 |

## 根因

1. `merge_movies.boxset_like()` 使用 `pack\b`，把 “Limited Edition Gift Pack” 误判为 boxset，与单版本商品形成 `boxset_vs_single` 冲突，导致 Tomorrow Never Dies 的 2 个 ASIN 被降级。
2. Iron Man 的 `external_work_candidate` 在重放候选重算中从 1.00 降为 0.65，出现多个 tied top candidate；`movie-merge-v2` 因此将已有的高置信 active 关联撤销。

## 修复

- `boxset_like()` 去掉过宽的 `pack\b`，只保留 box set / collection / multi-film / double feature / triple feature / quadrilogy / anthology 等明确合集信号。
- `merge_movies` 增加 `protected_link()`：对现有 active、confidence >= 0.95 的关联，弱 pair 决策不得撤销；记录 `protected` 而非 `demoted`。
- `match_imdb_candidates` 的 `external_work_candidate` upsert 保留已有更高分及 auto_link 状态，避免重放把 reviewed-catalogue 的高分证据覆盖成低分。

## 定向重放验证

在隔离的 `etl_airflow_replay` 上恢复 3 个 ASIN 的正式关联，然后只重跑 `etl.merge_movies.run('etl_airflow_replay')`：

- `demoted_count = 0`
- `protected = 2` 条（B00005JPS8 与两个共享 tt0371746 的 pair）
- 3 个 ASIN 均重新关联到 active canonical movie
- 活动电影数 = 15,063，与正式库一致
- 仍保留 3 个 merged 历史实体（未删除历史）

证据：

- [before](replay-association-before.json)
- [after](replay-association-after.json)
- [merge report](replay-merge-report.json)

**范围说明：** 这是 2026-12-23 的定向重放验证；2026-12-24 已在全新副本上完成完整重放，结果见下节。

## 2026-12-24 完整重放补充

已在全新 `etl_airflow_replay` 上完整重跑 `amazon_movies_full_replay`：15/15 任务成功，约 34 分钟；`demoted_count=0`，3 个 ASIN 均为 active canonical movie；正式库与重放库各 16,433 条 active 商品映射，对称差 0。完整证据见 [docs/evidence/airflow/2026-12-24](../../airflow/2026-12-24/)。
