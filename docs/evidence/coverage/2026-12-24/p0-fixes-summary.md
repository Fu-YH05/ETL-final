# 最后一次正确性收尾（2026-12-24）

## 1. Harry Potter 已确认版本与全部命中商品分开

`Harry Potter` 关键词现在返回：

| 指标 | 数值 |
|---|---:|
| 有效电影作品 | 8 |
| 已确认商品版本（唯一 active ASIN） | 17 |
| 已关联候选电影（商品待确认） | 0 |
| 待审核商品 | 10 |
| 全部命中商品 | 27 |
| 历史合并实体 | 0 |
| 去重网页 | 0 |

正式三引擎 `series_summary` 只统计 17 个 active 版本；溯源页同时显示 17 和 27，并明确 10 个是待审核商品。完整 API 结果见 [api-checks.json](api-checks.json)。

## 2. 单侧高置信关联保护

`merge_movies` 改为逐 ASIN 判断保护状态，不再使用 `all()` 一次性决定整对商品：

- 强 + 强：保留双方；
- 强 + 弱：只撤销弱侧；
- 弱 + 强：只撤销弱侧；
- 弱 + 弱：按原规则处理。

只有强侧仍关联 old canonical 时，不退役 old canonical，也不关闭它的 cross-product 映射。`merge_movies` 的报告会分别记录 `protected_asins` 和 `demoted_asins`。

## 3. 候选最高分、决策证据与来源保持一致

`match_imdb_candidates` 的 upsert 现在把 `score`、`decision_status`、`evidence`、`rule_version`、`source_record_id` 作为一个整体选择：

- 新分更低：保留旧 `auto_link` 及其证据、规则、来源；
- 新分更高：采用新证据、规则、来源；
- 同分：旧 `auto_link` 优先，否则采用新记录。

`product_movie` 写入使用 upsert 返回的最终分数、证据和规则，不再混用新旧字段。

## 4. 新增回归测试

- 单侧强关联、双方强、双方弱；
- 临时数据库实际执行 `merge_movies.run`：强强/强弱/弱强/弱弱、0.95 阈值、跨电影重新绑定保护、连续两次执行、movie/product_movie/merge_mapping/merge_decision 校验；
- 候选 upsert 旧 1.00 / 新 0.65、同分不同证据、新分更高；
- 3 个真实 ASIN 在正式库和重放库均为 active canonical；
- 正式库与重放库 16,433 条 active 商品映射集合完全一致；
- Harry Potter 8 / 17 / 0 / 10 / 27（有效作品/已确认电影版本/pending+active/待审核/全部命中）；
- 网页多商品实体按 movie_id、product_id、规范化 URL、决策去重；
- 缓存 token 与标题目录 mtime 校验；
- 质量门结果 token 失效标记；
- 交付清单包含重放修复相关文件。

测试结果：启用 PostgreSQL 集成测试 **217 passed**（约 41 秒）；不启用可选集成测试 **216 passed, 1 skipped**。质量门单独存储后，测试套件不再因实时质量检查耗时数分钟。

## 5. 质量门改为存储结果

覆盖率看板不再在页面加载时运行 17 项质量门。`python -m warehouse.coverage --refresh-quality` 运行一次并存储结果，页面读取最近一次结果；测试套件从分钟级恢复到约 16 秒。当前正式库结果：17/17 通过，耗时约 108 秒，结果见 [quality-gate-production.json](quality-gate-production.json)。

## 6. 缓存校验

覆盖率缓存现在要求同时匹配 `database`、`snapshot`、`token`、`titles.json` 的 mtime；质量门缓存在 token 变化或缺失时标记为 stale。缓存写入失败时返回 `persisted=false` 与 `write_error`，页面显示明确警告。标题目录缺失时，标题相关 Top-N 与分层字段显示为不可用，而不是静默按空集合计算。

## 7. 交付清单

已把以下此前遗漏的核心修复文件补入 `docs/交付清单.md` 的文件清单和 `git add` 命令：

```text
etl/merge_movies.py
etl/match_imdb_candidates.py
tests/test_acceptance.py
tests/test_merge_select.py
tests/test_candidate_upsert.py
```

## 8. 网页多商品关联去重

`lineage` 的 page_url 查询现在按以下标识去重：

- 电影：`movie_id`
- 商品：`product_id`
- 网页：规范化 `page_url`
- 合并决策：`decision_id` 或规范化证据

避免一个网页关联两个同电影商品时，电影卡片、版本数、合并决策重复。

当前 `wh_bulk_release_v3.page` 没有重复的规范化 URL；已用合成重复商品/网页数据覆盖 `_dedupe_page_entities` 分支，实际出现重复网页时会走同一逻辑。

## 9. 全量重放

已创建全新 `etl_airflow_replay`（生产 `public` schema 副本），恢复后计数为 `raw_review=7,911,684`、`product_edition=253,059`、`product_movie=21,236`、`movie=19,948`、`etl_run=206`。使用 `ETL_DATABASE_OVERRIDE=etl_airflow_replay` 启动 Airflow，新运行 ID：`manual__2026-12-24T04:39:18+00:00`。

运行结果：

- 状态 `success`，15/15 任务成功，总耗时约 34 分钟；
- 生产 `etl_run` 仍为 206 条，重放库为 211 条；
- 生产与重放库 `raw_review=7,911,684`、`product_edition=253,059`、`product_movie=21,236`、`movie=19,948`；
- 正式库与重放库各 16,433 条 active 商品映射，对称差 **0**；
- `merge_movies` 报告 `executed_count=26`、`demoted_count=0`、`protected=0`；
- 3 个 ASIN 均为 active canonical movie。

完整调度记录、15 个任务日志、隔离与合并报告见 [docs/evidence/airflow/2026-12-24](../../airflow/2026-12-24/)。

## 10. 第二轮：26 条高置信度映射退化与修正

第一次完整重放后，进一步比较 `confidence`、`rule_version`、`evidence` 发现 26 条高置信度商品关联被低置信度合并结果覆盖：20 条 0.97→0.65、4 条 0.97→0.60、2 条 0.96→0.65。根因是普通 `merge` 分支对 `product_movie` 无条件 upsert。

修复：

- 新增共享 `etl/product_movie.py`，仅在新 confidence 更高时更新已有映射；
- `merge_movies`、`match_imdb_candidates`、`enrich_catalog` 全部改用该 upsert；
- 合并决策置信度保留在 `merge_decision`，商品关联置信度保留在 `product_movie`；
- 对账增加 confidence/evidence/rule，使用 `allow_override=False` 并断言 `current_database()`；
- 新增 3 个真实退化 ASIN 和 26 条差异归档；
- 候选 upsert 同步更新基础属性，并输出 calculated / persisted 两组结果。

完整问题分析见 [confidence-regression-analysis.md](confidence-regression-analysis.md)，修复前差异见 [product-movie-confidence-diff-before.json](product-movie-confidence-diff-before.json)。修复后已在全新副本上再次完整重放：15/15 任务成功，约 33 分 20 秒，confidence/evidence/rule 差异为 0；结果见 [docs/evidence/airflow/2026-12-24-r2](../../airflow/2026-12-24-r2/)。

## 11. 全部商品映射与 pending+active 边界

扩大到全部 21,236 条 `product_movie` 后，发现 26 个 pending ASIN 从 needs_review/0.30/movie-merge-v1 提升为 active/0.65 或 0.60/movie-merge-v2，共 1,508 条原始评论。它们与 26 条高置信度退化 ASIN 的交集为 0，属于旧规则迁移的弱侧提升，不是 16,433 条正式电影映射退化。完整列表见 [pending-active-boundary.json](pending-active-boundary.json)，分析见 [pending-active-boundary.md](pending-active-boundary.md)。

溯源页已把已确认电影版本限定为 `movie.status=active` + `classification=movie` + `relation_type=edition_of`，pending+active 单独显示为“已关联候选电影（商品待确认）”。Harry Potter 显示 8/17/0/10/27（有效作品/已确认版本/pending+active/待审核/全部命中）。

## 12. 同规则幂等性

第一次同规则执行（`manual__2026-12-24T09:10:23+00:00`）发现：26 个 pending+active 商品被 `classify_products` 重新分类为 movie（`confirmed_by_imdb` 从 41 变为 67），9 张业务表中只有 `product_edition` 不一致。根因是 `movie-merge-v2` 实体合并规则被当作产品类型确认依据。

修复 `classify_products.confirmed_by_link()` 排除 `movie-merge-v2` 后，当前业务状态与 S1 完全一致；再次完整执行 `manual__2026-12-24T10:19:23+00:00`，15/15 成功，约 58 分钟，9 张业务表 `identical=true`。`merge_movies` 本次 `executed_count=0`、`demoted_count=0`、`protected=0`。证据见 [docs/evidence/idempotency/2026-12-24](../../idempotency/2026-12-24/) 与 [docs/evidence/airflow/2026-12-24-idempotency](../../airflow/2026-12-24-idempotency/)。
