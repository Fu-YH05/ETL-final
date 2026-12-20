# PostgreSQL 专项优化实验（PG-01～PG-04）

- 时间：2026-12-18
- 快照：`bulk_20261215_v2`
- 实验 Schema：`exp_pg`（独立复制，不修改正式快照）
- PostgreSQL：16，宿主机 55432
- 轮数：每组 5 轮，正式计时前预热 1 次；PG-01/04 每轮重建索引后测量
- 原始记录：[pg-optimization.json](../data/reports/pg-optimization.json)、[执行计划全文](../data/reports/pg-optimization.md)

## 实验环境

`exp_pg` 复制了三张表，只保留实验需要的列：

| 表 | 行数 | 大小 |
|---|---:|---:|
| `exp_pg.review` | 663,016 | 103 MB |
| `exp_pg.movie` | 15,063 | 1.5 MB |
| `exp_pg.genre` | 34,507 | 3.0 MB |
| `exp_pg.review_month`（预聚合） | 181 | 24 kB |
| `exp_pg.movie_genre_stats`（反规范化） | 35,215 | 4.1 MB |

正式快照 `wh_bulk_20261215_v2` 未被写入；实验结束后 `exp_pg` 可随时删除重建。

## 结果汇总

单位 ms，取 5 轮中位数。

| 编号 | 实验 | 优化前 | 优化后 | 加速比 | 结果一致 |
|---|---|---:|---:|---:|---|
| PG-01 | 选择性评分查询（`score_tenths=10`） | 63.93 | 28.10 | 2.27× | ✅ |
| PG-01B | 高频评分查询（`score_tenths=50`，对照） | 67.86 | 59.26 | 1.15× | ✅ |
| PG-02 | 月度评分聚合 | 104.52 | 1.15 | 90.7× | ✅ |
| PG-03 | Drama 类型 2000 年后 Top20 | 72.58 | 4.15 | 17.5× | ✅ |
| PG-04 | 单片评分统计（单列索引） | 81.09 | 2.04 | 39.8× | ✅ |
| PG-04 | 单片评分统计（复合索引） | 81.09 | 1.67 | 48.7× | ✅ |

每组 5 轮原始样本、均值、标准差、最小/最大值都在 JSON 中；所有实验的优化前后返回内容完全一致。

## 各项说明

### PG-01 全表扫描与 B-tree 索引

- 查询：`SELECT count(*) FROM exp_pg.review WHERE score_tenths = 10`。
- 优化前：`Parallel Seq Scan`，约 64 ms。
- 优化后：`Bitmap Index Scan on idx_review_score`，约 28 ms。
- 原因：评分 10 约 5.8 万行，占 8.8%，索引过滤后仍需回表计数，收益有限但稳定。

**PG-01B 负面对照**：`score_tenths = 50` 有 33 万行，占 49.8%。即使建立索引，规划器仍选择并行全表扫描，优化后中位数 59 ms，仅比基线快约 13%。这说明**低选择性列上的单列索引收益很小**，不能把“建索引”当成通用优化。

### PG-02 实时聚合与预聚合

- 基线：对 663,016 条评论按 `date_trunc('month', to_timestamp(review_time_unix))` 实时分组，约 105 ms。
- 优化：预聚合表 `review_month` 只有 181 行，查询约 1.2 ms，加速 90.7×。
- 代价：预聚合表 24 kB，需要在 ETL 末尾或快照发布时重建一次；对固定维度的统计查询收益最大。

### PG-03 多表关联与反规范化

- 基线：`review`、`movie`、`genre` 三表关联后过滤 Drama + 2000 年后，再聚合排序，约 73 ms。
- 优化：预先构建 `movie_genre_stats`（35,215 行、4.1 MB），直接过滤排序，约 4.1 ms，加速 17.5×。
- 说明：反规范化把 Join 和聚合成本前移到构建阶段；查询只扫描 4 MB 表，适合固定的榜单/分类统计。

### PG-04 单列索引与复合索引

- 查询：`WHERE movie_id = %s AND score_tenths = 50`，`movie_id` 取评论量最高的电影。
- 无索引：81 ms；单列 `(movie_id)`：2.04 ms（39.8×）；复合 `(movie_id, score_tenths)`：1.67 ms（48.7×）。
- 原因：单列索引先定位 4,210 条评论再过滤；复合索引直接在索引内完成两个条件，回表更少。
- 复合索引比单列索引再快约 1.22×，但索引更大，写入维护成本更高。

## 执行计划摘要

完整计划见 [pg-optimization.md](../data/reports/pg-optimization.md)。关键节点：

| 实验 | 基线 | 优化后 |
|---|---|---|
| PG-01 | `Parallel Seq Scan on review` | `Bitmap Index Scan on idx_review_score` |
| PG-01B | `Parallel Seq Scan on review` | 仍为 `Parallel Seq Scan`（索引未占优） |
| PG-02 | `Parallel Seq Scan` + `GroupAggregate` | `Seq Scan on review_month`（181 行） |
| PG-03 | 三表 `Hash Join` + 聚合 | `Seq Scan on movie_genre_stats`（4 MB） |
| PG-04 | `Parallel Seq Scan` | 单列 `Bitmap Index Scan`；复合 `Bitmap Index Scan on idx_review_movie_score` |

## 结论与限制

1. 收益最大的是**预聚合**（90.7×）和**反规范化**（17.5×），它们把重复计算前移到构建阶段。
2. 索引收益取决于选择性：`movie_id` 这种高选择性条件可加速 40×；`score=50` 这种覆盖近半表的条件几乎无效。
3. 复合索引在“等值 + 等值”场景优于单列索引，但需要权衡索引体积和写入开销。
4. 本实验只测查询耗时，索引/预聚合的构建时间未计入；实际系统需要根据写入频率决定是否保留。
5. 单机 PostgreSQL、数据全部在 shared_buffers 可缓存范围内，绝对耗时不能直接外推到更大数据量。
6. 所有数字来自本机 5 轮中位数，原始样本和计划全文已保留，可复现命令：

```powershell
$env:PYTHONPATH='f:\ETL'
.\.venv\Scripts\python.exe -m experiments.pg_optimization --rounds 5
```