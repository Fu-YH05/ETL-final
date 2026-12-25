# 分析快照 Schema 契约

快照：`bulk_release_v3`（schema `wh_bulk_release_v3`，version 2）

每个 `.schema.json` 描述一张表：粒度、业务主键、数据来源、每列的类型与可空性。
字段顺序与类型以 `warehouse/snapshot.py`、`warehouse/release.py` 为唯一来源，
由 `scripts/export_schema.py` 导出，并由 `tests/test_schema_contract.py` 校验一致性。

| 表 | 粒度 | 主键 | 行数 | 列数 |
|---|---|---|---:|---:|
| movie | 一行一部电影作品 | movie_id | 15,063 | 8 |
| edition | 一行一个 Amazon 商品版本 | product_id | 253,059 | 14 |
| page | 一行一条商品—网页关联 | product_id, page_url | 623 | 2 |
| credit | 一行一个作品—人员—角色 | movie_id, person_id, role | 159,378 | 4 |
| genre | 一行一个作品—类型 | movie_id, genre | 34,507 | 2 |
| review | 一行一条逻辑评论（去重后） | review_id | 663,016 | 14 |
| movie_stats | 一行一部作品的评论聚合 | movie_id | 15,063 | 7 |
| classification | 一行一个商品分类 | classification | 5 | 3 |
| dim_date | 一行一个自然日 | date_key | 114,321 | 18 |
| movie_release_event | 一行一次上映事件 | release_event_id | 31,153 | 23 |
| movie_release_selection | 一行一个作品的一条口径选择 | movie_id, rule | 20,806 | 9 |
