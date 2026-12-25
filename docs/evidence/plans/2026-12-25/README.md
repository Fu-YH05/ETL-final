# 三引擎执行计划分析（2026-12-25）

回答"为什么快、为什么慢"，而不只是"谁快"。只对白名单内的三个只读模板开放，采集过程与性能计时分开口径。

## 一、覆盖范围与采集方式

| 引擎 | 采集方式 | 是否执行查询 | 得到的信息 |
|---|---|---|---|
| PostgreSQL | `EXPLAIN (ANALYZE, BUFFERS, FORMAT JSON)` | 是（额外执行一次） | 算子树、实际行数、成本、Planning/Execution 时间、是否索引、是否全表扫描 |
| Spark SQL | `DataFrame.queryExecution().executedPlan()` | 否（只编译） | 物理算子、是否 Shuffle、是否广播连接、谓词/分区下推、是否 Adaptive |
| Neo4j | `EXPLAIN <cypher>` | 否（只估算） | 算子树、是否索引查找、是否标签扫描、是否多跳 Expand |

约束：`warehouse/plans.py` 的 `PLAN_QUERIES` 白名单之外一律拒绝，接口 `POST /api/plan` 只接受目录内已有查询；计划采集结果不写入任何计时字段，报告中的性能数字仍来自 `warehouse-three-engine-v9.json` 的五轮计时。

## 二、三个用例的实际结论

| 用例 | PostgreSQL | Spark SQL | Neo4j |
|---|---|---|---|
| `ratings` 评分与高分评论 | 全表扫描 `movie`(15,063) 与 `movie_stats`(13,265)，Execution 12.0 ms | BroadcastHashJoin + Exchange + PushedFilters | `NodeByLabelScan` 后 Filter，无索引 |
| `review_activity` 评论时间分布 | 聚合扫描大表，Execution 446.6 ms | HashAggregate + Exchange，无广播 | `NodeByLabelScan` → `Expand(All)`，按评论年份聚合 |
| `actor_pairs` 两人合作 | 聚合 + Sort，Execution 793.3 ms | BroadcastHashJoin + HashAggregate + Exchange | `NodeUniqueIndexSeek` 起点 + 两层 `Expand(All)` |

可以直接得到的解释：

- PostgreSQL 三个查询都走全表扫描，这是"全量聚合"下合理的选择，不是缺索引的缺陷；`ratings` 只扫 1.5 万行的维表，所以 12 ms 完成，而 `actor_pairs` 要聚合 62 万组，达到 793 ms。
- Spark 的 `ratings` 与 `actor_pairs` 都用了 BroadcastHashJoin（小维表自动广播），`review_activity` 因两侧都是大表而只能 Exchange，这与"Spark 在这类查询上更慢"的现象一致：慢的不是算子选择，而是作业启动与 Shuffle 固定开销。
- Neo4j 只在 `actor_pairs` 上用到 `NodeUniqueIndexSeek`，另外两个查询从标签扫描起步，说明图模型对"从人物出发的多跳"最有效，对"全量时间聚合"没有优势。

## 三、必须说明的局限

- Neo4j 用 `EXPLAIN` 只给估算，**拿不到 DB Hits**，因此 `db_hits_estimated` 输出为 0。这是查询模式决定的，不是采集失败；要 DB Hits 必须用 `PROFILE`，那会真正执行查询并改变缓存状态，与"计划分析与计时分离"的原则冲突。本项目选择不取该指标，也不在报告中编造。
- PostgreSQL 的 `EXPLAIN ANALYZE` 会实际执行一次查询，界面已注明"额外执行一次分析查询，不计入上方计时"。
- Spark 计划是逻辑编译结果的物理计划，不代表实际调度；AQE 生效时运行时还会改写计划。
- 本功能只覆盖 3 个模板，其余 24 个模板仍只有语句展示，没有计划分析。

## 四、复现

```powershell
# 服务启动后
curl -X POST http://127.0.0.1:8086/api/plan -H "Content-Type: application/json" \
  -d '{"query":"ratings","parameters":{}}'
```

原始返回见本目录 `ratings.json`、`review_activity.json`、`actor_pairs.json`。