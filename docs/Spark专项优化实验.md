# Spark 专项优化实验（SP-01～SP-05）

- 时间：2026-12-18
- 快照：`bulk_20261215_v2`
- 集群：Spark 4.0.1 standalone，1 Master + 2 Worker × 2 核 × 4 GB（共 4 核 / 8 GB）；SP-05 改为 1 Worker × 4 核 × 8 GB 对照
- 实验数据：`hdfs://namenode:9000/warehouse/experiments/spark`（独立目录，不修改正式快照）
- 轮数：每份记录 5 轮，正式计时前预热 2 次，同组变体交替先跑
- 原始记录：[comparison.json](evidence/spark/comparison.json)（汇总）、7 份不可覆盖的 `run-*.json`（见文末）

## 实验数据

从正式快照的 `review`、`movie` 中各取需要的列，落在独立目录：

| 数据集 | 行数 | 大小 | 说明 |
|---|---:|---:|---|
| `review-slim`（Parquet） | 663,016 | 2.27 MB | 4 列明细，列式基线 |
| `review-json`（JSON） | 663,016 | 84.81 MB | 同一份数据写成行式 JSON |
| `review-partitioned`（Parquet） | 663,016 | 3.77 MB | 按 `score_tenths` 分区，用于裁剪 |
| `movie-slim`（Parquet） | 15,063 | 0.54 MB | `movie_id` + `release_year`，用于 Join |

## 测量方法

1. 底层 DataFrame 只读一次（避免每个样本重复列目录），**每个样本重新构建聚合 / Join / 过滤计划**再执行。第一版把已聚合的 DataFrame 连跑 5 次，Spark 会走极快路径，测出的 40 ms 与 84.81 MB 的 JSON 体量矛盾，已废弃该写法。
2. 调度顺序按实验分别设置：SP-01～SP-03 预热 2 次，5 轮计时按正序 / 逆序交替；SP-04 先做 2 轮清缓存预热，计时按固定顺序「不缓存 → 明细缓存 → 结果缓存」执行（缓存组依赖前一步的物化结果）；SP-05 每份记录只有一个变体，预热 3 次后计时 5 轮。统计取中位数，`samples_ms` 保留全部原始样本。
3. 每份记录写入独立文件 `docs/evidence/spark/run-<UTC时间戳>.json`，脚本拒绝覆盖同名文件；本次共 7 份，SP-01～SP-04 由 2 份核心记录合成 10 个样本，SP-05 双 Worker 由 3 份记录合成 15 个样本。
4. 每个样本对返回结果做 SHA-256 摘要：轮内不同方案摘要相同才算“结果一致”，跨记录摘要也相同才算可复现；不一致时进程以非零码退出。
5. 每个变体保存最后一次执行提取的 `executedPlan`（`isFinalPlan=true`，含 AQE 最终计划）；SP-01～SP-03、SP-05 另存该次执行的 Task 数、Task 级读取字节、Shuffle 读写字节与 Executor 运行时间。**执行计划与运行指标只对应最后一次执行**，逐轮保存的是耗时与结果摘要。
6. SP-04 不采集上述 Task / Shuffle 指标（缓存命中与回源的计划分组不具可比性），改为记录缓存构建耗时、缓存占用与收益平衡次数，因此该实验的 `runtime` 为空。
7. 集群拓扑不依赖手工标签：`alive_workers`、`total_cores`、`worker_memory_mb`、`executor_count`、`executor_memory_mb` 均从 Master / Executor REST API 读取。

## 结果汇总

单位 ms，均为合并后的中位数（SP-01～04 为 10 个样本，SP-05 为 15 / 10 个样本）。

| 编号 | 实验 | 对照组 | 优化组 | 加速比 | 结果一致 |
|---|---|---|---:|---:|---:|---|
| SP-01 | JSON 行式与 Parquet 列式（按评分聚合） | 304.98 | 205.70 | 1.48× | ✅ |
| SP-02 | Parquet 分区裁剪（`score_tenths=10`） | 136.47 | 96.90 | 1.41× | ✅ |
| SP-03 | Shuffle Join 与 Broadcast Join | 486.20 | 255.49 | 1.90× | ✅ |
| SP-04 | 不缓存与缓存聚合结果 | 187.01 | 38.17 | 4.90× | ✅ |
| SP-05 | 双 Worker × 2 核与单 Worker × 4 核 | 433.30 | 397.44 | 1.09× | ✅ |

均值与标准差见 [comparison.md](evidence/spark/comparison.md)；SP-05 的 1.09 倍差值小于两组标准差（52.9 / 52.2），不能当作稳定性能差异。

## 各项说明

### SP-01 JSON 与 Parquet 列式存储

- 查询：按 `score_tenths` 分组计数并排序，输出 5 行。
- 存储：84.81 MB → 2.27 MB（**37.3 倍**，节省 97.3%）。
- 实际读取：Task 级 `inputBytes` **84,809,963 B → 255,390 B**（约 332 倍）。两者的 `ReadSchema` 都被裁剪成 `struct<score_tenths:int>`，但 JSON 是行式文本，字段裁剪发生在读入并解析之后，输入文件仍要整份扫描；Parquet 直接只读 `score_tenths` 这一列的列块。两者 Task 数都是 20。
- 耗时只降 32.6%（1.48×），远小于读取量降幅：剩余时间是作业调度、Shuffle（约 2.4 KB）和驱动端聚合开销。
- 结论：行式 JSON 适合交换与排错，不适合作为分析主存储；这也是正式快照采用 Parquet 的原因。本次对照同时包含布局、编码、压缩与文件数差异，不能把收益单独归因于“列式”一项。

### SP-02 Parquet 分区裁剪

- 查询：`score_tenths = 10` 计数。
- 数据文件：全扫描 7 个文件、2.27 MB；目标分区 4 个文件、0.51 MB（候选文件字节减少 77.4%）。
- 实际读取：**256,901 B → 3,838 B**（减少 98.5%）。全扫描时列裁剪已经把 2.27 MB 压到 256 KB，再叠加分区裁剪才得到这个量级。
- 执行计划确认下推：`PartitionFilters: [isnotnull(score_tenths), (score_tenths = 10)]`。
- 墙钟只快 1.41×：作业总量只有 MB 级，任务启动与调度是固定成本。
- 代价：分区表总体 3.77 MB，比不分区的 2.27 MB **增加 65.7%**，且小文件更多（20 个分区目录）。这是“用存储和小文件换裁剪”的典型权衡。

### SP-03 Shuffle Join、默认 Join 与 Broadcast Join

三组，同一查询（`review` 关联 `movie` 后按 `release_year` 聚合排序）：

| 方案 | 中位数 | Task 数 | Shuffle 读 / 写 |
|---|---:|---:|---:|
| `hint('merge')` 强制 SortMergeJoin | 486.20 ms | 33 | 1.63 MB / 1.62 MB |
| 不加提示（默认） | 269.71 ms | 21 | 47.6 KB / 27.0 KB |
| `broadcast()` 强制广播 | 255.49 ms | 21 | 47.6 KB / 27.0 KB |

- 计划确认：强制解是 `SortMergeJoin` + 双侧 `Exchange hashpartitioning`；默认解与广播解的最终计划都是 `BroadcastHashJoin` + `BroadcastQueryStage`。
- 默认 Join 已经自动选择广播（movie 仅 0.54 MB），人工 `broadcast()` 只比默认快 5.3%，且两组样本区间重叠——**小维表场景下人工提示没有显著额外收益**。
- 真正省掉的是 Shuffle：1.63 MB → 47.6 KB，Task 数 33 → 21。
- 限制：广播要求维表能放进 Executor 内存；维表变大后需要重新评估。

### SP-04 Cache / Persist

三个变体严格隔离：不缓存组每轮从 Parquet 重算；明细缓存组 `cache()` 663,016 行后重算；结果缓存组只缓存 181 行聚合结果（`repartition(4)`）。每组前后都 `clearCache()` / `unpersist(blocking=True)`，并用执行计划确认生效。

| 变体 | 中位数 | 标准差 | 相对不缓存 | 计划关键节点 |
|---|---:|---:|---:|---|
| 每次从 Parquet 重算 | 187.01 ms | 13.65 | 1.00× | `FileScan parquet`（只读 1 列） |
| 缓存明细后重算 | 166.33 ms | 59.19 | 1.12× | `InMemoryTableScan`（缓存了 4 列） |
| 缓存聚合结果后读取 | 38.17 ms | 6.34 | **4.90×** | `InMemoryTableScan`（2 列） |

- **缓存明细没有稳定收益**：中位数快 11%，但标准差 59.2 远大于 20.7 ms 的差值，两个记录各有一次 290–325 ms 的离群样本。原因是该查询只用 `review_time_unix` 一列，Parquet 列裁剪后读取量本来就小；而明细缓存按行保存全部 4 列，命中时仍要反序列化这些行，省掉的是 HDFS 读取而不是解析与聚合开销。
- **缓存聚合结果收益 4.90 倍**：等价于物化视图，适合仪表盘同一统计被反复刷新。
- 构建成本：明细缓存构建 285.7 / 248.4 ms，缓存占用 3.88 MB，收益平衡点 16.4 / 10.4 次查询；结果缓存构建 248.8 / 234.6 ms，占用 4.3 KB，收益平衡点 **约 2 次**。两者结论完全不同：明细缓存要问十几次才回本，结果缓存查询两次即可回本。
- 另一条经验：第一版把 200 个 shuffle 分区的聚合结果直接缓存，重复读取要调度 200 个任务，反而比不缓存慢 3 倍；`repartition(4)` 与 4 核匹配后才有收益。

### SP-05 固定计算资源下的 Worker 拓扑对照

只改拓扑，总核数与 Worker 声明总内存保持不变：

| 配置 | 中位数 | 样本数 | 真实拓扑（REST API） |
|---|---:|---:|---|
| 2 Worker × 2 核 | 433.30 ms | 15 | `alive_workers=2, total_cores=4, worker_memory_mb=8192, executor_count=2, executor_cores=4` |
| 1 Worker × 4 核 | 397.44 ms | 10 | `alive_workers=1, total_cores=4, worker_memory_mb=8192, executor_count=1, executor_cores=4` |

- 两种配置都是 4 核、8192 MB Worker 声明内存、默认并行度 4、21 个 Task，单个 Executor 可用内存也都是 434.4 MB；差别只在 Executor 个数（2 vs 1）。
- 本次单 Worker 中位数快 8.3%，但两组分布大幅重叠（双 Worker 355–550 ms，单 Worker 304–499 ms），且差值小于标准差，**不能得出“扩容会变慢”的结论**，只能说明在这个数据规模下没有观测到扩容收益。
- 可能原因（未用网络/Shuffle 指标证实）：作业只有 663,016 行、2.8 MB 输入，跨容器传输与调度开销与并行收益同量级；双 Worker 的 Shuffle 数据需要跨容器交换。
- 需要注意：双 Worker 配置下应用可用的 Executor 总内存更多（868.8 MB vs 434.4 MB），这一项对双 Worker 有利，但它仍未更快。

## 与上一版结论的差异

| 项目 | 上一版 | 本版（有证据支持） |
|---|---|---|
| SP-04 明细缓存 | “变慢 6%，缓存越多越差” | 三组严格隔离后中位数略快 11%，但方差过大，**无稳定收益** |
| SP-04 结果缓存 | 5.05× | 4.90×，并补充构建成本、占用与平衡点（约 2 次） |
| SP-03 | 仅 Shuffle 与 Broadcast | 增加默认 Join：Spark 已自动广播，人工提示只快 5.3% |
| SP-02 读取量 | 用 HDFS 文件大小代替 I/O | 文件字节与实际 `inputBytes` 分开表述（256,901 B → 3,838 B） |
| SP-05 | 单 Worker 快 1.11×，未固定内存 | 固定 8 GB 内存、记录真实拓扑与 Executor；差值在噪声范围内 |
| 结果校验 | 只比较最后一轮 | 每个样本 SHA-256，轮内与跨记录都校验，不一致即非零退出 |

## 执行计划摘要

| 实验 | 对照组 | 优化组 |
|---|---|---|
| SP-01 | `FileScan json`（`ReadSchema` 只有 `score_tenths`，但行式文本仍整份扫描），`inputBytes` 84.8 MB | `FileScan parquet` 只读该列列块，255 KB |
| SP-02 | `FileScan ... 7 files`，`PartitionFilters: []` | `FileScan ... 4 files`，`PartitionFilters: [(score_tenths = 10)]` |
| SP-03 | `SortMergeJoin` + 双侧 `Exchange hashpartitioning(200)` | `BroadcastHashJoin` + `BroadcastQueryStage`（默认解与广播解相同） |
| SP-04 | 每轮 `FileScan parquet` + `Exchange` | `InMemoryTableScan`（明细 4 列 / 结果 2 列） |

完整计划在 `docs/evidence/spark/comparison.json` 的 `plans` 字段。

## 复现命令

一条命令跑完整个流程（停界面、双 Worker 两轮、单 Worker 两轮、恢复双 Worker 再补一轮、汇总、恢复界面并做真实查询校验）：

```powershell
powershell -ExecutionPolicy Bypass -File scripts\run_spark_experiment.ps1 -Rounds 5
```

注意：`-Clean` 会删除 `docs/evidence/spark` 下已有的 `run-*.json` 和汇总文件，只在确实要废弃整批旧记录时才手工加上。`compare` 会把目录下所有 `run-*.json` 合并统计，因此重跑前应先把上一批记录移到独立批次目录，避免不同批次混在一起。

单次运行（不切换拓扑）：

```powershell
docker compose -f docker-compose.warehouse.yml exec client python3 -m experiments.spark_optimization run --only core --rounds 5
docker compose -f docker-compose.warehouse.yml exec client python3 -m experiments.spark_optimization run --only sp05 --rounds 5 --label 2workers-2cores
docker compose -f docker-compose.warehouse.yml exec client python3 -m experiments.spark_optimization compare
```

脚本会用 Master API 等待集群空闲后再开跑，因为常驻查询界面会占满 4 个核心，导致作业停在 `Initial job has not accepted any resources`。

`docs/evidence/spark/` 未被 `.gitignore` 忽略，同步 GitHub 时需与代码一并提交，否则报告引用的原始记录无法核验。

## 结论与限制

1. 收益排序：**缓存聚合结果（4.90×）> Broadcast Join（1.90×，相对强制 Shuffle）> JSON→Parquet（1.48×）> 分区裁剪（1.41×）> 扩容（未观测到收益）**。
2. 存储格式的收益主要体现在**物理读取量**（332 倍），耗时只降 32.6%，因为剩余是调度、Shuffle 与驱动端开销。
3. 分区裁剪省读取但增存储（+65.7%，小文件更多）；中小数据量下应结合查询频率决定是否分区。
4. 缓存是唯一能成倍降低查询耗时的手段，但要看命中次数：明细缓存约 10–16 次才回本，聚合缓存约 2 次回本。
5. 集群扩容在本数据量下没有可测收益，不能把“Worker 更多”当作性能结论。
6. 所有耗时均在单机 Docker、HDFS 与 Spark 同机部署条件下测得，绝对数值不能外推到多机生产环境；实验数据独立存放，正式快照未被修改。