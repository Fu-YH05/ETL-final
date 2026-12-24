# 26 个 pending 商品关联变化与统计边界（2026-12-24）

## 现象

将 `product_movie` 对账范围从正式电影映射扩大到全部 21,236 条商品映射后，发现 26 个 pending ASIN 的电影关联发生变化：

| 项目 | 正式库 | 重放库（r2） |
|---|---|---|
| 商品分类 | pending | pending |
| 电影状态 | needs_review | active |
| 关联置信度 | 0.30 | 0.65（22 个）/ 0.60（4 个） |
| 规则 | movie-merge-v1 | movie-merge-v2 |
| 关联电影 | tentative / needs_review | canonical active |

这 26 个 ASIN 合计对应 **1,508 条原始评论**。完整列表与旧/新状态见 [pending-active-boundary.json](pending-active-boundary.json)。

## 与之前 26 条高置信度退化的关系

- 两组的 ASIN 交集为 **0**；
- r2 的 `merge_movies` 报告执行了 26 组合并，每组合并都包含一个原高置信度退化 ASIN；
- 原高置信度退化修复保留了强侧 0.97/0.96 证据，同时允许弱侧从 tentative/needs_review 提升到 active canonical movie。

因此这是旧规则 `movie-merge-v1` 数据迁移到 `movie-merge-v2` 时，弱侧待确认商品获得提升的结果，不是 16,433 条正式电影映射的退化。r2 时这些商品仍为 pending，但已关联 active 电影。

## 统计边界修正

溯源页面原来的 `active_products` 只按电影状态统计，会把 pending+active 商品计入“已确认商品版本”。现已改为：

- 已确认电影版本：`movie.status=active` + `classification=movie` + `relation_type=edition_of`，按唯一 ASIN；
- 已关联候选电影（商品待确认）：`movie.status=active` + `classification=pending` + `edition_of`；
- 待审核商品：关联到 `needs_review` 电影的商品；
- 历史合并关联：`movie.status=merged` + `classification=movie`。

Harry Potter 当前显示：8 部有效作品、17 个已确认电影版本、0 个 pending+active、10 个待审核商品、27 个全部命中商品。

## 同规则幂等性发现与修复

对 r2 状态进行同规则第二次执行时，发现 `classify_products` 会把上述 26 个 pending+active 商品重新分类为 movie（`confirmed_by_imdb` 从 41 变为 67）。这是真实的一次幂等性差异。

修复：`classify_products` 的 `confirmed_by_link()` 明确排除 `movie-merge-v2` 关联，分类与实体匹配保持分离；`product_movie` 的选择增加确定性排序。应用修复后，当前业务状态与 S1 完全一致（包括 product_edition）；随后新的同规则幂等性验证（`manual__2026-12-24T10:19:23+00:00`）15/15 成功，9 张业务表 S1/S2 完全一致（`identical=true`），`classify_products` 保持 `confirmed_by_imdb.movie=41`。详见 [idempotency/2026-12-24](../../idempotency/2026-12-24/) 与 [airflow/2026-12-24-idempotency](../../airflow/2026-12-24-idempotency/)。
