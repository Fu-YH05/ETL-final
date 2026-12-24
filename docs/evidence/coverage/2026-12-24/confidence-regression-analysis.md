# 26 条高置信度关联退化：根因、修复与回归验收（2026-12-24）

## 问题

2026-12-24 第一次全量重放后，active 商品映射集合仍为 16,433 条、对称差 0，但进一步比较 `confidence`、`rule_version`、`evidence` 发现 26 条高置信度关联被低置信度合并结果覆盖：

| 原置信度 | 重放后置信度 | 数量 |
|---:|---:|---:|
| 0.97 | 0.65 | 20 |
| 0.97 | 0.60 | 4 |
| 0.96 | 0.65 | 2 |

26 条规则均由 `amazon-catalog-imdb-v1` 变为 `movie-merge-v2`。完整差异见 [product-movie-confidence-diff-before.json](product-movie-confidence-diff-before.json)。

代表样本：

- `B0006IIPIK`：0.97 → 0.65；
- `B00006ADEM`：0.97 → 0.65；
- `0790731010`：0.97 → 0.65。

## 根因

`merge_movies` 的普通 `merge` 分支在写入 `product_movie` 时使用无条件 upsert：

```sql
ON CONFLICT (product_id, movie_id) DO UPDATE SET
    confidence=excluded.confidence,
    evidence=excluded.evidence,
    rule_version=excluded.rule_version
```

合并决策使用两侧候选的较小值；当一侧是 0.97、另一侧是 0.65 时，会把双方都写成 0.65。此前新增的保护只在 `decision != 'merge'` 的撤销分支生效，普通 merge 分支没有保护。

## 修复

新增共享 upsert `etl/product_movie.py`：

```sql
ON CONFLICT (product_id, movie_id) DO UPDATE SET
    confidence=excluded.confidence,
    evidence=excluded.evidence,
    rule_version=excluded.rule_version
WHERE product_movie.confidence IS NULL
   OR excluded.confidence > product_movie.confidence
```

所有 `product_movie` 写入路径统一使用该 upsert：

- `etl/merge_movies.py`；
- `etl/match_imdb_candidates.py`；
- `etl/enrich_catalog.py`。

合并决策置信度保留在 `merge_decision`，商品与电影的关联置信度保留在 `product_movie`；合并成立不会降低已有更强的商品关联证据。

## 验收扩展

- 双库对账增加 `confidence`、`rule_version`、`evidence`；
- 对账连接使用 `dsn(..., allow_override=False)`，并断言 `current_database()` 分别为 `etl` 与 `etl_airflow_replay`；
- 新增 3 个真实退化 ASIN 回归测试；
- 新增全部 26 条差异归档；
- 新增 `PRODUCT_MOVIE_UPSERT` 的强保留、强升级、同分保留测试；
- 新增临时数据库集成测试，实际执行 `merge_movies.run`，验证强弱/弱强/强强/弱弱、映射与连续两次执行；
- 候选 upsert 同步更新 work_type/title/year/genres，并输出 calculated 与 persisted 两组结果；
- 修复后重新创建全新副本并完整重放，验收目标为 confidence/evidence/rule 差异为 0。

## 修复后重放结果

2026-12-24-r2 在全新 `etl_airflow_replay` 上完整重放：15/15 任务成功，约 33 分 20 秒；`merge_movies` 报告 `demoted_count=0`、`protected=0`。

对账结果：

- Active 商品映射：16,433 / 16,433，集合对称差 **0**；
- `confidence` / `rule_version` / `evidence` 差异：**0**；
- 26 条此前退化的 ASIN 全部保留正式库原置信度、原规则、原证据；
- 3 个历史 ASIN 仍为 active canonical movie；
- 生产 `etl_run` 仍为 206 条。

修复后差异见 [product-movie-confidence-diff-after.json](product-movie-confidence-diff-after.json)；完整重放证据见 [docs/evidence/airflow/2026-12-24-r2](../../airflow/2026-12-24-r2/)。
