# Neo4j 专项优化实验（NG-01～NG-04）

- 时间：2026-12-19（本版为 NG-02 业务口径修正后的重跑批次）
- 快照：`bulk_20261215_v2`（token `8966326a-6a99-431c-9a14-4692a219e884`）
- 环境：Neo4j 5.26.35 Community，单实例 Docker 部署，客户端容器 `etl-client-1` 通过 `bolt://neo4j:7687` 访问
- 实验数据：正式快照本身（只读查询），**不复制、不修改节点与关系**；NG-01 的临时索引带 `exp_` 前缀，用 `try/finally` 保证删除
- 轮数：每份记录 5 轮正式计时，计时前预热 2 轮，同组变体按正序 / 逆序交替
- 原始记录：[comparison.json](evidence/neo4j/comparison.json)、[comparison.md](evidence/neo4j/comparison.md)，另有 2 份不可覆盖的 `run-*.json`（见文末）

## 图模型与实验参数

规模取自快照元数据 `(:WarehouseSnapshot {id, counts})`，与 PostgreSQL / HDFS 逐表行数一致：

| 项目 | 数量 |
|---|---:|
| `Movie` 节点 | 15,063 |
| `Review` 节点 | 663,016 |
| `Person` 节点 / `CREDIT` 关系 | 76,150 / 159,378 |
| `Genre` 节点 / `IN_GENRE` 关系 | 25 / 34,507 |
| `Edition` 节点 / `HAS_PAGE` 关系 | 253,059 / 623 |

`CREDIT` 关系的 `role` 取值为 `cast` / `starring` / `director`，同一人物可以在同一部电影上同时拥有演员关系和导演关系。因此"某演员的作品"必须限定 `role IN ['cast','starring']` 并按电影去重，否则会重复累计评论（NG-02 的修正原因，见文末）。

四组实验各固定一个业务参数，保证两个变体回答的是**同一个问题**：

| 编号 | 查询 | 固定参数 | 结果 | 独立基准 |
|---|---|---|---:|---|
| NG-01 | 某上映年份的电影部数 | `release_year = 2005` | 613 | 冻结快照期望值 |
| NG-02 | 某演员参演电影的评论总数 | `person_name = 'John Wayne'`（61 部作品） | **4,169** | 冻结快照期望值 |
| NG-03 | 电影评分与高分评论榜（`ratings` 模板） | `minimum=30, positive=0, limit=50` | 50 行 | PostgreSQL 同口径执行 |
| NG-04 | 某类型电影的评论总数 | `genre = 'Action'`（2,527 部电影） | 157,072 | 冻结快照期望值 |

## 测量方法

1. **计时与 PROFILE 分离**：计时样本只执行查询本身（`session.run(...).data()` 完整消费结果）。`PROFILE` 在全部计时结束后单独执行一次，只用于采集 DB Hits、Rows 与算子序列，其开销不进入任何样本。
2. 预热 2 轮后才开始正式计时；NG-02～NG-04 的两个变体按正序 / 逆序交替执行，避免某一方案总是获得更好的 JIT 与缓存状态。统计取中位数，`samples_ms` 保留全部原始样本。
3. **NG-01 的索引状态由流程控制**：实验前先读索引清单，若已存在同名 `exp_` 索引则直接中止（不删除来源不明的索引）；基线必须在建索引之前跑，否则规划器会自动改走索引；索引创建与优化组计时放在 `try` 中，`finally` 中删除，最后断言索引清单与实验前完全一致。
4. 每个样本对返回结果做 SHA-256 摘要：轮内两个变体摘要相同才算"结果一致"，跨记录也相同才算可复现；不一致时进程退出码为 1。
5. **业务基准校验**：摘要一致只能说明两个变体互相一致，不能说明口径正确。NG-01 / NG-02 / NG-04 对照冻结快照上的期望值（613 / 4,169 / 157,072）；NG-03 用 PostgreSQL 的 `ratings` optimized 模板同口径执行一次，比较两边的结果摘要。任一不通过即非零退出。
6. 每个变体记录实际的算子序列，并检查必须出现的算子与禁止出现的算子：NG-01 基线必须 `NodeByLabelScan` 且不得出现 `NodeIndexSeek`，优化组相反；NG-02 基线必须 `NodeByLabelScan` + `OrderedAggregation`，优化组必须 `NodeIndexSeek` + `Distinct`（证明按电影去重）且不得出现 `NodeByLabelScan`；NG-03 基线必须 `OptionalExpand(All)`，优化组不得出现任何 `Expand`；NG-04 基线必须 `OrderedAggregation`，优化组必须 `Genre` 唯一索引起步且不得 `NodeByLabelScan`。
7. 另存 `plans_differ`：两个变体的算子序列必须不同，相同即判实验无效。
8. 记录文件包含服务版本、快照 token 与逐表行数、执行前后的索引清单、临时索引的创建 / 删除 / 恢复状态、每项实验的业务基准校验结果，以及两个变体使用的完整查询文本。
9. `compare` 按批次校验，任一不满足即退出码 1，**且不写入新的汇总文件**（保留上一份有效结果）：快照名称 / token / 行数非空且一致、数据库版本一致、轮数一致且不少于 5、单份记录的实验编号不重复且与 `--only` 声明一致、本批次声明的实验编号齐全、每个变体固定为 `baseline` / `optimized`（不依赖 JSON 字段顺序）、每项实验至少 2 份独立记录、各记录查询文本与查询参数一致、每份记录的样本数与声明轮数相等且耗时为正值、PROFILE 的 DB Hits 存在、两个变体计划不同、`plan_checks` 全部命中、业务基准校验通过、NG-01 临时索引已删除且清单恢复。跨批次记录不应放在同一目录，历史批次用 `--batch` 单独汇总。
10. 加速比用未舍入的原始中位数相除后再取三位小数，避免两次舍入误差；汇总逻辑的异常输入（缺实验、缺变体、字段顺序颠倒、参数不一致、样本/摘要数量不符等）已固化为 `tests/test_neo4j_experiment.py` 的 12 个用例。
11. **Page Cache 指标为 N/A**：Neo4j 5.26 的 `PROFILE` 在 SLOTTED 运行时下每个算子的 `PageCacheHits/Misses` 恒为 0，Community 版也没有注册 `Page cache` JMX bean（`dbms.queryJMX` 返回空）。因此本实验采用查询耗时、DB Hits、算子输出行数与 PROFILE 计划分析性能，当前环境未获得可独立验证的 Page Cache 命中与未命中指标，不对缓存命中率作定量分析。

两个指标的读法也需要说明：DB Hits 是底层存储访问操作计数，**不能直接等同于磁盘物理读取次数**；PROFILE 中各算子 Rows 的合计反映遍历规模，**不代表同等数量的中间结果被物化**。

## 结果汇总

单位 ms，均为 2 份记录共 10 个样本合并后的中位数：

| 编号 | 实验 | 对照中位数 | 优化中位数 | 加速比 | DB Hits 降幅 | 计划是否改变 | 结果一致 | 业务基准 |
|---|---|---|---:|---:|---:|---:|---|---|---|
| NG-01 | 属性索引（无索引 → 有索引） | 6.777 | 2.260 | **3.00×** | 50.5× | ✅ | ✅ | ✅ |
| NG-02 | 遍历起点（电影出发 → 演员出发） | 172.691 | 3.329 | **51.9×** | 207.9× | ✅ | ✅ | ✅ |
| NG-03 | 预聚合（实时遍历 → 读取属性） | 351.678 | 22.335 | **15.7×** | 21.5× | ✅ | ✅ | ✅ |
| NG-04 | 类型过滤（先遍历后过滤 → 先过滤后遍历） | 138.784 | 23.884 | **5.81×** | 5.33× | ✅ | ✅ | ✅ |

均值、标准差与完整 DB Hits 见 [comparison.md](evidence/neo4j/comparison.md)。四组实验的 10 个样本全部落在同一结果摘要内，两份独立记录之间没有差异，业务基准校验全部通过。

## 各项说明

### NG-01 电影年份属性索引

| 方案 | 中位数 | 标准差 | DB Hits | 计划产出 Rows | 算子 |
|---|---:|---:|---:|---:|---|
| 无索引 | 6.777 ms | 0.491 | 30,981 | 15,678 | `NodeByLabelScan → Filter` |
| 有索引 | 2.260 ms | 0.421 | **614** | 615 | `NodeIndexSeek` |

- 查询：`MATCH (m:Movie {snapshot:$snapshot}) WHERE m.release_year = $year RETURN count(*)`，返回 613。
- 无索引时按 `Movie` 标签扫描全部 15,063 个节点，再逐行比较 `snapshot` 与 `release_year`；建索引后直接定位 613 个命中节点，多出来的 1 次访问是索引根节点。
- DB Hits 从 30,981 降到 614（**50.5 倍**），时间只降 3.00 倍：6.8 ms 里大部分是查询解析、事务与驱动往返的固定开销，索引省掉的是页内扫描。**选择性越高、数据量越大，索引的绝对收益越明显**。
- 索引构建成本：本批两份记录分别为 133.1 ms 与 339.0 ms（上一批为 117.3 / 142.4 ms）。两次构建时间存在较大波动，可能受到磁盘缓存、系统负载及数据库运行状态等因素影响，当前实验未对这些因素进行独立控制，因此按区间而不是单点表述。
- **收益平衡点**：每次查询约节省 `6.777 - 2.260 = 4.517 ms`。在忽略索引维护成本与数据更新开销的前提下，按本次中位耗时估算，需要执行约 **30 次（133.1 / 4.517）到 76 次（339.0 / 4.517）** 同类年份查询才能抵消一次性构建成本；上一批记录对应 26～32 次。结论是"这个索引适合被反复按年份过滤的查询，不适合一次性统计"，而不是"建索引一定划算"。
- 正式快照已有 `wh_movie(snapshot, movie_id)` 等唯一索引，但没有年份索引；临时索引只用于验证收益，**实验结束已删除**，执行前后的索引清单完全一致（`metrics.index_restored=true`）。

### NG-02 图遍历起点

| 方案 | 中位数 | 标准差 | DB Hits | 计划产出 Rows | 关键算子 |
|---|---:|---:|---:|---:|---|
| 电影出发 | 172.691 ms | 10.272 | 1,926,939 | 1,401,535 | `NodeByLabelScan(Movie)` + `OrderedAggregation` + `Apply` + `OrderedDistinct` |
| 演员出发 | 3.329 ms | 0.929 | **9,269** | 8,527 | `NodeIndexSeek(Person)` → `Expand(All)` → `Distinct` → `Expand(All)` |

- 两个变体都统计 John Wayne **参演**（`role IN ['cast','starring']`）电影的评论总数，按电影去重后为 61 部、**4,169** 条评论。
- 电影出发的写法是"先把 663,016 条评论按电影聚合，再筛出该演员的 61 部"。计划里出现 `NodeByLabelScan(Movie)`、`Apply`、`OrderedAggregation` 与最后的 `OrderedDistinct`，等于**先付出全量聚合的代价**，最后丢掉 99.6% 的结果。
- 演员出发从 `wh_person_name` 索引直接定位演员，沿 64 条 `CREDIT` 关系展开、按电影去重得到 61 部，再取对应评论。DB Hits 相差 **207.9 倍**，耗时相差 51.9 倍。
- 结论：图查询的代价主要由**入口选择度**决定，而不是由关系跳数决定。同一业务问题的两种写法在关系型 SQL 里往往会被优化器改写成同一计划，但在 Cypher 里起点写错就真的会全表扫。答辩时应当把 51.9 倍表述为"在该演员 61 部作品这一高选择性场景下，改用演员索引作为入口、提前过滤角色并按作品去重后的专项对照结果"，不能当成 Neo4j 相对 PostgreSQL 或 Spark 的性能优势。
- 限制：如果演员作品极多（例如参演数百部影片），或者按姓名匹配到同名的多个人物，起点优势会缩小；NG-02 测的是"选择性高的入口"这一典型场景。

### NG-03 实时遍历评论与预聚合属性

| 方案 | 中位数 | 标准差 | DB Hits | 计划产出 Rows | 关键算子 |
|---|---:|---:|---:|---:|---|
| 实时遍历（baseline） | 351.678 ms | 30.813 | 2,218,707 | 763,567 | `NodeByLabelScan(Movie)` + `CALL` 子查询 `OptionalExpand(All)` |
| 预聚合属性（optimized） | 22.335 ms | 1.969 | **102,972** | 85,488 | `NodeByLabelScan(Movie)` + `CacheProperties` + `Filter` |

- 用的是项目里真实的两套查询模板：`warehouse.queries.statement('ratings', 'neo4j', profile)`，`baseline` 用 `CALL (m) { OPTIONAL MATCH (m)<-[:REVIEWS]-(r:Review) ... }` 现场聚合，`optimized` 直接读 `movie.review_count / scored_count / score_sum / positive_count`。
- 两者都返回同样的 50 行榜单，摘要一致；再用 PostgreSQL 的 `ratings` optimized 模板同口径执行，结果摘要 `888cfd2a82acd6df…` 与 Neo4j 完全一致，说明这套预聚合属性与 PostgreSQL 的 `movie_stats` 表口径相同。
- 这是**用存储换查询**：发布快照时把 4 个聚合值写到 15,063 个 `Movie` 节点上（与 `movie_stats` 表同源），查询时不再触达 `Review`。DB Hits 从 2,218,707 降到 102,972（21.5 倍），耗时降 15.7 倍。
- 限制：属性值需要在数据更新时重算；本项目在快照发布阶段物化，因此只对"当前快照"成立。若评论持续写入，就必须引入增量维护或定时刷新，否则会读到过期统计。`baseline` 模板在真实界面里保留，正是为了让这条改进可以被对照验证。
- 这是最适合与另两个引擎横向讨论的一项：PostgreSQL 用预聚合统计表、Spark 用聚合结果缓存、Neo4j 用节点属性，三者是同一个"预先算好、查询时只读"的思路。但三组实验的查询、基线与环境不同，**不能据此排三个数据库的性能名次**。

### NG-04 类型过滤位置

| 方案 | 中位数 | 标准差 | DB Hits | 计划产出 Rows | 关键算子 |
|---|---:|---:|---:|---:|---|
| 先遍历再过滤 | 138.784 ms | 8.828 | 1,885,573 | 1,403,876 | `NodeByLabelScan(Movie)` → `OrderedAggregation` → `Apply` → `NodeUniqueIndexSeek(Genre)` |
| 先过滤再遍历 | 23.884 ms | 2.695 | **354,063** | 319,201 | `NodeUniqueIndexSeek(Genre)` → `Expand(All)` ×2 |

- 两个变体都统计 Action 类型 2,527 部电影的评论总数，返回 157,072，与独立基准一致。
- 先遍历的版本对全部 15,063 部电影（含 12,536 部非 Action）做了评论聚合，再按类型丢弃；PROFILE 的算子 Rows 合计是 1,403,876，为先过滤版本的 4.4 倍，说明多出来的遍历是实打实的。
- DB Hits 降 5.33 倍，耗时降 5.81 倍，两者接近；`Genre` 上本来就有唯一索引，两个版本的入口查询都不慢，差别全在中间结果的规模。
- 结论：把选择性高的条件放在遍历之前，是图查询里最容易落地、也最容易在 SQL 里被优化器自动完成的一步。Neo4j 的 `COST` 规划器**不会**把"先聚合后过滤"改写成"先过滤后聚合"，这类改写必须由查询写法保证。
- 限制：收益与类型选择性直接相关。Drama 有 8,483 部电影，若换成 Drama，先过滤版本仍要展开约一半评论，差距会显著缩小。

## 执行计划摘要

| 实验 | 对照组 | 优化组 |
|---|---|---|
| NG-01 | `NodeByLabelScan(m:Movie)` → `Filter(snapshot, release_year)`，30,981 DB Hits | `NodeIndexSeek(exp_movie_release_year)`，614 DB Hits |
| NG-02 | `NodeByLabelScan(m:Movie)` + `Expand(All)` + `OrderedAggregation` + `Apply` + `OrderedDistinct`，1,926,939 DB Hits | `NodeIndexSeek(p:Person)` → `Expand(All)` → `Distinct` → `Expand(All)`，9,269 DB Hits |
| NG-03 | `NodeByLabelScan(m:Movie)` + `Apply` + `OptionalExpand(All)`（`CALL` 子查询逐电影展开评论），2,218,707 DB Hits | `NodeByLabelScan(m:Movie)` + `CacheProperties` + `Filter`，102,972 DB Hits |
| NG-04 | `NodeByLabelScan(m:Movie)` → `OrderedAggregation` → `Apply` → `NodeUniqueIndexSeek(g:Genre)`，1,885,573 DB Hits | `NodeUniqueIndexSeek(g:Genre)` → `Expand(All)` ×2，354,063 DB Hits |

完整的算子序列与 `PROFILE` 文本在 `docs/evidence/neo4j/comparison.json` 各变体的 `operators`、`plan_text` 字段里；逐算子 DB Hits/Rows 明细在每份 `run-*.json` 的 `variants.*.profile.operators_detail` 中。

## 修正记录：NG-02 曾重复统计评论

上一版（2026-12-18 批次）的 NG-02 两个变体都没有限定 `CREDIT.role`。John Wayne 在快照中共有 **64 条** `CREDIT` 关系（`starring` 60、`cast` 1、`director` 3），却只对应 **61 部**电影：Big Jake、The Alamo、The Comancheros 三部同时存在演员与导演关系，评论被重复累计 70 + 66 + 47 = **183 条**，结果被高估为 4,352。旧记录里优化组的 PROFILE 也已经显示沿 64 条关系展开，与当时正文写的"61 条"不符。

修正内容：

1. 两个变体都增加 `WHERE c.role IN ['cast','starring']`，与 `warehouse/queries.py` 的 `ACTOR_GRAPH` 口径一致；
2. 两个都按电影去重（`WITH DISTINCT m`），即使同一人物在一部电影上出现多条演员关系也不会重复；
3. 增加业务基准断言（NG-02 = 4,169），并在 `compare` 中把"基准校验通过"作为合并的前置条件；
4. 旧的两份记录与汇总整体移入 `docs/evidence/neo4j/historical/`，不再参与汇总，保留作为历史凭据。

这件事本身值得写进数据治理章节：**"两个方案结果摘要一致"只能证明它们算法相同，不能证明业务口径正确**。本轮所有查询因此都增加了独立基准校验，NG-03 更是直接与另一个引擎对拍。

## 复现命令

一条命令跑完"两次独立实验 → 按批次汇总 → 检查临时索引已删除 → 校验查询界面"：

```powershell
powershell -ExecutionPolicy Bypass -File scripts\run_neo4j_experiment.ps1 -Rounds 5
```

单次运行与汇总：

```powershell
docker compose -f docker-compose.warehouse.yml exec client python3 -m experiments.neo4j_optimization run --rounds 5
docker compose -f docker-compose.warehouse.yml exec client python3 -m experiments.neo4j_optimization compare
```

- `compare` 只汇总指定批次目录（默认 `docs/evidence/neo4j`，可用 `--batch <目录>` 指定）下的 `run-*.json`，并校验 token、版本、轮数、记录份数、查询文本与业务基准；不同批次不要放在同一目录，否则会因查询文本或摘要不同而被判为不一致。
- 上一批（NG-02 口径有误）的记录已移入 `docs/evidence/neo4j/historical/`，不再参与汇总，仅作历史凭据。
- 记录文件名带 UTC 时间戳且拒绝覆盖，`docs/evidence/neo4j/` 未被 `.gitignore` 忽略，同步 GitHub 时需与代码一并提交。
- 实验不停止查询界面：Neo4j 只承受只读查询，没有像 Spark 那样的 CPU 抢占问题。脚本结束时仍会调用 `/api/run` 做一次真实三引擎查询并用 `warehouse.acceptance answer` 校验，本次输出 `acceptance record is valid`。

## 结论与限制

1. 收益排序：**遍历起点（51.9×）> 预聚合（15.7×）> 类型过滤位置（5.81×）> 属性索引（3.00×）**。前三项改变的是"访问多少数据"，第四项只改变"怎么找到起点"，所以索引的绝对耗时收益最小。
2. DB Hits 的降幅（最高 207.9 倍）普遍大于耗时降幅（最高 51.9 倍）。毫秒级查询里固定开销占比很高，只报加速比会低估计划优化的效果，只报 DB Hits 又会高估用户体验改善，两个指标要一起看。
3. 预聚合是本项目 Neo4j 侧收益最高的结构性优化，也直接支撑了界面里 `ratings`、`popular_cast` 等模板的 optimized 模式；代价是数据更新时需要维护统计属性。
4. 四组实验都保留限制：NG-01 绝对耗时只有 6.8 ms，且索引构建成本受磁盘缓存与系统负载影响、当前未单独控制，收益平衡点在 30～76 次查询之间；NG-04 若换成大类型（Drama）收益会明显缩小；NG-02 的 51.9 倍依赖演员这个高选择性入口。
5. 全部实验在单机 Docker、Neo4j Community、默认页缓存配置下测得，绝对数值不能外推到多机或集群部署；正式快照的节点、关系与索引均未被修改。

## 原始记录

- [run-20261219T175456Z.json](evidence/neo4j/run-20261219T175456Z.json)
- [run-20261219T175504Z.json](evidence/neo4j/run-20261219T175504Z.json)
- 历史批次（NG-02 口径有误，仅作凭据）：[historical/](evidence/neo4j/historical/)