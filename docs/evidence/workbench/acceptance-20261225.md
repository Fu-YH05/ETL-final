# 工作台四页面实际验收（2026-12-25）

数据库、8086 工作台与 Spark Standalone 集群已恢复后，使用真实浏览器（Microsoft Edge 159 headless，1440×1100）完成了页面交互验收。代码状态为 `3a8892f` 加 favicon 修复及验收证据。

## 环境

- PostgreSQL 16：`127.0.0.1:55432`，`pg_isready` 接受连接，快照 `bulk_release_v3`。
- 工作台：`http://127.0.0.1:8086`，加载最新集成分支代码（`/opt/etl/.tmp_v3_review`）。
- Spark Standalone：Master 在线，2 个 worker；浏览器验收后工作台创建的 `Amazon Movie Warehouse` 应用 `app-20261224175239-0001` 使用 4 核运行。
- 浏览器验收期间无 JavaScript 异常，控制台错误 0 条（补上 favicon 后复测）。

## 四页面交互结果

| 页面 | 实际动作 | 结果 |
|---|---|---|
| `/` 单库分析 | 页面加载，选择 `release_year`，计时 1 轮并点击运行 | 目录 26 个查询；6 个单库结果组全部 100 行，`complete=true`、`consistent=true`；页面提示三引擎六组一致及单轮计时警告 |
| `/federation` 多数据库协作 | 选择 `popular_cast`，类型 Adventure、2 人、limit 10，并行模式，计时 1 轮 | 5 个协作查询可选；返回 10 行；4 个阶段行；`accepted=true`、`complete=true`、`nonempty=true`；页面显示单轮警告 |
| `/coverage` 覆盖率看板 | 打开页面并点击“刷新统计” | 显示 253,059 商品、16,433 已确认电影商品、232,336 待确认商品、7,102,862 待确认有效评论；分层表加载正常 |
| `/lineage` 数据溯源 | 点击 Harry Potter 示例按钮 | 显示 8 部有效电影、17 个已确认电影版本、10 个待审核商品、27 个全部命中商品；电影与版本面板展开 |

## 额外交互

- 协作页运行 `director_trend`：生成“平均星级随上映年变化”SVG 图，演员选择器有 10 项，返回 22 行。
- 协作页运行 `quality_network`：生成“高口碑电影合作网络”SVG 图，演员选择器有 12 项，返回 10 行。
- 协作页运行 `popular_cast` 的 compare 模式：8 个耗时条、8 个结果来源、2 个串并行阶段区，均正常显示。
- 四个页面共享同一套四入口导航，当前页 `aria-current=page` 正常。

## 接口验收

- `GET /api/catalog`：200，26 个查询。
- `GET /api/federation/catalog`：200，5 个协作查询。
- `POST /api/run`：200，`release_year`，6 组结果，`complete=true`、`consistent=true`。
- `POST /api/federation/run`：200，`popular_cast` 并行模式，`accepted=true`、`complete=true`、`nonempty=true`、`consistent=null`。
- `GET /api/coverage`：200，商品 253,059，待确认 232,336，分层数据正常。
- `GET /api/lineage?kind=title&value=Harry%20Potter`：200，有效电影 8、已确认电影版本 17。

## 证据文件

- [浏览器验收 JSON](live-acceptance-20261225.json)
- [接口验收 JSON](api-acceptance-20261225.json)
- [单库查询截图](20261225-main-release-year.png)
- [热门二人组合并行截图](20261225-federation-popular-pairs.png)
- [导演趋势图截图](20261225-federation-director-trend.png)
- [高口碑合作网络图截图](20261225-federation-quality-network.png)
- [全部对比模式截图](20261225-federation-popular-compare.png)
- [覆盖率看板截图](20261225-coverage.png)
- [数据溯源截图](20261225-lineage-harry-potter.png)

说明：单轮计时的数字只用于交互验收，不作为性能结论；正式性能结论仍使用 `v3-cluster-5x.json` 的 5 轮实验。
