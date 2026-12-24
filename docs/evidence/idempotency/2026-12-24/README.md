# 同规则幂等性验证（2026-12-24）

## 方法

以 r2 完成后的 `etl_airflow_replay` 为 S1，不重新从生产库复制，在同一数据库上再次执行相同 `amazon_movies_full_replay` DAG，得到 S2。比较时排除运行 ID、时间戳和审计历史计数，只比较业务表：

- product_edition
- product_movie
- movie
- external_work_candidate
- merge_decision
- merge_mapping（active）
- field_selection（valid_to IS NULL）
- raw_review
- review_mapping

使用 `scripts/idempotency_snapshot.py` 生成 count + PostgreSQL 64 位文本哈希和；对账连接使用 `allow_override=False`。

## 第一次同规则执行：发现 26 个分类变化

运行 `manual__2026-12-24T09:10:23+00:00` 后，S1 与 S2 的 9 张业务表中只有 `product_edition` 不一致，其他 8 张表完全一致。

差异来自 26 个 pending+active 商品：第一次 r2 后它们仍是 pending，同规则第二次执行时 `classify_products` 根据 active `movie-merge-v2` 关联把它们重新分类为 movie；`confirmed_by_imdb` 从 41 变为 67。

这是真实的一次幂等性差异。根因是 `classify_products` 将实体合并规则 `movie-merge-v2` 也当作产品类型确认依据，分类与实体匹配没有完全分离。

## 修复

`classify_products.confirmed_by_link()` 现在明确排除 `movie-merge-v2`：

```python
return bool(link and link[1] == 'active' and link[2] != 'movie-merge-v2')
```

并给 `product_movie` 的选择增加确定性排序。应用修复后，当前业务状态与 S1 完全一致（见 `s1-after-classification-fix.json`），随后触发了新的同规则幂等性运行 `manual__2026-12-24T10:19:23+00:00`。

## 证据

- [s1.json](s1.json)：r2 完成后的基线
- [s2-before-classification-fix.json](s2-before-classification-fix.json)：第一次同规则执行后的状态
- [s2-before-classification-fix.compare.json](s2-before-classification-fix.compare.json)：仅 product_edition 不同的对比
- [s1-after-classification-fix.json](s1-after-classification-fix.json)：应用分类修复后与 S1 一致的当前状态

## 最终同规则验证

运行 `manual__2026-12-24T10:19:23+00:00` 在分类修复后再次完整执行，15/15 任务成功。S1 与 S2 的 9 张业务表 `identical=true`、`differences=[]`：

- product_edition 253,059
- product_movie 21,236
- movie 19,948
- external_work_candidate 22,068
- merge_decision 1,585
- merge_mapping（active）176
- field_selection（current）75,323
- raw_review 7,911,684
- review_mapping 7,911,684

`classify_products` 保持 `confirmed_by_imdb.movie=41`、pending 508；`merge_movies` 本次 `executed_count=0`、`demoted_count=0`、`protected=0`。完整运行证据见 [docs/evidence/airflow/2026-12-24-idempotency](../../airflow/2026-12-24-idempotency/)。

最终对比文件：

- [s2.json](s2.json)：最终同规则执行后的状态
- [s2.compare.json](s2.compare.json)：`identical=true`
