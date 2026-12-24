# 覆盖率、V4 候选层与高评论量试点（2026-12-23）

## 1. 当前覆盖率

| 分类 | 商品数 | 原始评论 | 有效评论 |
|---|---:|---:|---:|
| movie | 16,433 | 664,273 | 664,264 |
| series | 3,166 | 125,798 | 125,795 |
| boxset | 1,120 | 17,706 | 17,705 |
| non_movie | 4 | 969 | 969 |
| pending | 232,336 | 7,102,938 | 7,102,862 |
| **合计** | **253,059** | **7,911,684** | **7,911,595** |

已确认电影商品占 6.49%，电影有效评论占 8.40%；待确认商品占 91.81%，待确认有效评论占 89.78%。**pending 是未知，不是已确认的非电影。**

## 2. 待确认评论的高度集中

按原始评论量排序的待确认 ASIN：

| 范围 | 原始评论 | 占待确认评论 | 有候选标题 ASIN | 有标题评论 | 无标题评论 |
|---|---:|---:|---:|---:|---:|
| Top 100 | 85,463 | 1.20% | 4 | 3,452 | 82,011 |
| Top 1,000 | 631,389 | 8.89% | 39 | 23,529 | 607,860 |
| Top 5,000 | 2,031,914 | 28.61% | 292 | 110,149 | 1,921,765 |
| Top 10,000 | 3,085,825 | 43.44% | 679 | 191,413 | 2,894,412 |

**关键结论：高评论量待确认 ASIN 几乎都是“无候选标题”层。** Top 10,000 中只有 679 个在 UCSD 2014/2018 目录中有候选标题；其余 9,321 个、约 289 万条评论没有标题证据。因此：

- 仅靠现有 UCSD 目录的 V4 T1 无法解决高评论量层；
- 必须结合评论正文、Amazon 网页存档或其他 ASIN 元数据源；
- 高评论量层混有电视剧，不能仅按评论量判定电影。

## 3. V4 主标题 T1 候选层

已实现独立 schema `v4_candidate`，不修改 `public.product_edition`，也不修改冻结的 `bulk_release_v3`。

- 规则：`pending + untitled_not_inspected`，IMDb `titleType=movie`，年份 <= 2013；仅主标题匹配，未含 `title.akas` 别名扩展。
- 唯一标题候选：**9,806 个商品、9,277 部作品、143,895 条有效评论**；其中 524 部作品已在 v3 快照，8,753 部为新作品。
- 状态：`high_confidence` 40 个（539 条有效评论）；`candidate` 9,766 个（143,356 条）；`ambiguous` 5,640 个（121,585 条，classification=movie）；`unresolved` 216,377 个（classification=pending）。
- **当前没有新增 `confirmed` 商品。** `classification=movie` 只表示电影类候选；只有独立人工复核后才能写成 confirmed。
- 条件投影：仅当 9,806 个唯一标题候选全部通过验证时，电影商品 16,433 → 26,239；电影作品 15,063 → 23,816；电影有效评论 664,264 → 808,159（约 10.21%）。
- 与既有分析 `classification-coverage-analysis.json` 的 primary 结果（9,801 / 9,272 / 143,871）相差 5 个商品、5 部作品、24 条有效评论，属于边缘规则差异，需人工确认。
- 含 `title.akas` 的既有分析为 10,806 个商品、10,172 部作品、159,395 条有效评论；本脚本尚未纳入别名扩展。

原始记录：

- [v4-candidate-summary.json](v4-candidate-summary.json)
- [v4-candidate-unique-title.csv](v4-candidate-unique-title.csv)（9,806 个唯一标题候选）
- [v4-candidate-high-confidence.csv](v4-candidate-high-confidence.csv)（40 个有年份证据）

### Harry Potter 版本口径

关键词 `Harry Potter` 命中 8 部有效电影、17 个已确认商品版本（唯一 ASIN）、10 个待审核商品、全部 27 个命中商品。正式三引擎 `series_summary` 只统计 17 个 active 版本；通用溯源页将 17 和 27 分开显示。

## 4. Top 100 无标题待确认 ASIN 试点

- 选取规则：`pending + untitled_not_inspected + UCSD 目录无候选标题`，按原始评论量降序。
- 100 个 ASIN，合计 **85,287 条原始评论/有效评论**。
- 每个 ASIN 抽取 3 条评论样本（按 helpful_votes、时间排序，正文截断 800 字符）。
- 试点文件：[top100-pilot.csv](top100-pilot.csv)、[top100-pilot-summary.json](top100-pilot-summary.json)。

### 人工抽查前 20 个 ASIN

前 20 个 ASIN 覆盖 18,141 条评论，评论正文已经能直接识别出：

- **True Blood**：电视剧（1 个 ASIN）；
- **Iron Man (2008) 2-Disc Ultimate Edition**：电影（6 个 ASIN）；
- **Cars (2006)**：电影（8 个 ASIN）；
- **Jeff Dunham: Spark of Insanity**：单口喜剧特辑（4 个 ASIN，需按规则判定 movie/TV）；
- **Food, Inc. (2008)**：纪录片电影（1 个 ASIN）。

详见 [top20-manual-review.csv](top20-manual-review.csv)。这说明：

1. 评论正文对高评论量无标题商品是有价值的分类/实体证据；
2. 但 Top 100 中确实混有电视剧和特辑，不能按评论量直接批量判电影；
3. 需要保留证据、置信度和人工/规则复核，不能把“评论里提到某片名”直接当成该 ASIN 的电影身份。

**样本独立性提醒：** 复核 Top 100 的 300 条评论样本后，三条正文组合只有 16 组；前 20 个 ASIN 只有 5 组。因此 `15/20` 不是独立准确率估计，只能作为“评论正文可以识别片名”的探索性证据。分组明细见 [review-group-analysis.json](review-group-analysis.json)。下一步应使用完整评论集合做跨 ASIN 评论重合分析，而不是用这 300 条重复样本估计准确率。

### Wayback 探测

已实现 `etl.pending_pilot --wayback`，通过 Wayback CDX 检查 `amazon.com/dp/<ASIN>` 是否有 200 快照。本次环境访问 `web.archive.org` 时 SSL 握手超时，探测结果记录为 `network_error`（首个请求失败后跳过剩余请求），见 [wayback-probe-summary.json](wayback-probe-summary.json)。脚本已就绪，可在网络可用的环境继续运行；当前不能把“网络失败”解释为“没有存档”。

## 5. 质量门、缓存与重放差异

- 覆盖率看板的 `quality_gate` 改为最近一次存储的只读质量检查结果，页面加载时不重新执行；需要刷新时运行 `python -m warehouse.coverage --refresh-quality`。Airflow 副本的质量门结果仍单独保存在验收证据中。
- 磁盘缓存改为按 `database + snapshot` 隔离，并在读取时核对 `cache.database`、`cache.snapshot`；旧的共享 `coverage.json` 不再使用。
- 3 个 ASIN 重放关联退化已核实并修复：`boxset_like` 的 `pack\b` 误判、`movie-merge-v2` 撤销已有高置信 active 关联。定向重跑 `merge_movies` 后 `demoted_count=0`，3 个 ASIN 均回到 active canonical movie。详见 [replay-association-summary.md](replay-association-summary.md)。
- 本次是定向重放验证，不是完整 68 分钟 Airflow DAG 重跑；提交前仍建议用全新副本再跑一次。

## 5. 结论

- V4 主标题 T1 找到 9,806 个唯一标题候选、8,753 部候选新作品，但其中 9,766 个缺少年份证据、尚无人工 confirmed；即使全部验证通过，也只能把电影有效评论覆盖率从 8.40% 提到约 10.2%。它不是 710 万条待确认评论的完整解决方案。
- 高评论量层的真正机会在 Top 1,000～Top 10,000 的无标题 ASIN；Top 100 试点已证明评论正文可以识别具体电影/电视剧，但必须配合证据与规则。
- 下一阶段应优先：Top 1,000 半自动试点、Wayback 可用性探测、评论正文候选标题提取、V4 别名扩展；不建议继续投入 646 条人工标注。
