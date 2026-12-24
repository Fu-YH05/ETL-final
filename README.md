# Amazon 电影数据仓库

正式快照为 `bulk_release_v3`。三引擎部署、查询演示和验收见 [期末数据仓库说明](docs/期末数据仓库说明.md)、[三引擎部署](docs/三引擎部署.md) 与 [课程要求逐项验收](docs/课程要求逐项验收.md)。最终报告见 [项目报告](docs/项目报告.md)（PDF：[项目报告_终版.pdf](项目报告_终版.pdf)），存储设计见 [数据存储设计说明书](docs/数据存储设计说明书.md)（PDF：[数据存储设计说明书.pdf](数据存储设计说明书.pdf)），提交前文件清单见 [交付清单](docs/交付清单.md)。查询界面另提供 `/lineage` 通用数据溯源中心和 `/coverage` 覆盖率看板；V4 主标题候选层与 Top 100 试点证据见 [docs/evidence/coverage/2026-12-23](docs/evidence/coverage/2026-12-23/)，本轮 P0 收尾、高置信度映射修复与 pending+active 边界证据见 [docs/evidence/coverage/2026-12-24](docs/evidence/coverage/2026-12-24/)。Airflow full replay 已在独立数据库副本上验证：2026-12-23 原始重放见 [docs/evidence/airflow/2026-12-23](docs/evidence/airflow/2026-12-23/)，2026-12-24 P0 收尾后的完整重放见 [docs/evidence/airflow/2026-12-24](docs/evidence/airflow/2026-12-24/)，修复 26 条高置信度映射退化后的再次完整重放（r2）见 [docs/evidence/airflow/2026-12-24-r2](docs/evidence/airflow/2026-12-24-r2/)，同规则幂等性验证见 [docs/evidence/airflow/2026-12-24-idempotency](docs/evidence/airflow/2026-12-24-idempotency/)，跨 ASIN 评论重合实验见 [docs/evidence/analysis/cross-asin-overlap-2026-12-24.md](docs/evidence/analysis/cross-asin-overlap-2026-12-24.md)，V4 抽样质量评估见 [docs/evidence/analysis/v4-quality-audit-2026-12-24.md](docs/evidence/analysis/v4-quality-audit-2026-12-24.md)，V3 工作区冻结见 [FREEZE.md](docs/evidence/acceptance/bulk_release_v3/FREEZE.md)。下文保留原 ETL 作业的复现说明。

多数据库协作扩展由 PostgreSQL、Neo4j 和 Spark 共同完成五类查询。了解引擎分工与统计口径见[多数据库协作查询](docs/多数据库协作查询.md)，使用工作台、命令行或 HTTP 接口见[协作查询运行与验收](docs/协作查询运行与验收.md)。六个用例已完成 Spark Standalone 两 worker/四核五轮实验（24 组、120 个样本、独立复算 24/24；3 个 executor 核 + 1 个 launcher 核）。热门二人/三人组合并行加速 1.342×/1.143×，但仍慢于最快单库 Neo4j；详见[集群五轮报告](docs/evidence/federation/cluster-5x-report.md)。

作业要求与完成情况见 [项目报告](docs/项目报告.md)。旧 `etl.run_pipeline` 全范围 IMDb 导入入口已停用。当前主模型以 `sql/compact_schema.sql` 为基础，应用迁移后为 `compact-006`。IMDb 只围绕已确认的 Amazon 作品按需筛选。见 [合并与选择规则](docs/合并与选择规则.md)。

全量解析 v2 已完成并与作业说明精确对齐：7,911,684 条评论、253,059 个产品、889,176 个非空用户；其中 7,911,595 条通过字段校验，89 条保留并标记异常。报告位于 `data/reconciliation-v2/full_reconciliation.json`，完整产品清单位于 `data/reconciliation-v2/product_manifest.csv.gz`。

旧 46.7 GB 派生数据库已在生成精确快照和恢复清单后移除，新紧凑主库已完成从原始 gzip 的流式装载。进度查看：

```powershell
Get-Content .local/compact-full-load.log -Tail 10
Get-Content .local/compact-full-load.err.log -Tail 20
```

完整数量核验已完成；已生成 40 个分层试采目标（离线选择，非成功抓取页）；在线试采首请求即被验证页拦截（证据在案），采集计划与限制见[采集计划与受限说明](docs/采集计划与受限说明.md)，当前仅保留一次限速试采的失败证据，未实现自动重试调度。同时 623 个第三方参考快照已全部评估（623/623 成功）并导入紧凑库（其来源仓库无 LICENSE，授权缺口如实标注）。不会先扩大 IMDb 导入。

当前已落实三项基础接口：紧凑 PostgreSQL 模型、全量文件流式解析器、固定离线验收样本。
解析与文件批次恢复可独立运行；数据库装载另有入口。现已增加下载续传、单进程爬虫、IMDb 暂存导入及顺序执行入口。
电影合并（三档决策+聚类一致性，规则见[合并与选择规则](docs/合并与选择规则.md)）、人物归一消歧（`person-merge-v2`）与字段级血缘（四类必演查询+五类业务查询，见 [lineage_queries.sql](sql/lineage_queries.sql)）已在 623 个有标题产品上实现；三条 Airflow DAG 已完成真实运行，电影与人物各 100 对独立人工评价集也已完成标注和评分。

Airflow 启动方式见下文的「Airflow 编排与答辩演示」。运行证据保存在 `data/audit/airflow/`。

## 运行解析与测试

在 `F:\ETL` 打开 PowerShell，使用 Python 3.11 或更高版本。项目运行依赖安装在 `.venv`，Airflow 继续由 Docker 镜像提供，不安装进本地 Python 环境。

```powershell
# 一键创建/修复虚拟环境、安装依赖并运行测试
powershell -NoProfile -ExecutionPolicy Bypass -File tools/setup_environment.ps1

# 已有环境时直接使用
.\.venv\Scripts\python.exe -m pip install -r requirements-dev.txt
.\.venv\Scripts\python.exe -m pytest -q
```

当前依赖分为 `requirements.txt`（运行依赖）与 `requirements-dev.txt`（在运行依赖基础上增加测试工具）。

```powershell
.\.venv\Scripts\python.exe -m tests.verify_merge_select          # 生产库不变量验收（36 项）
.\.venv\Scripts\python.exe -m tests.verify_fresh_acceptance      # 全新建库+快照+故障注入验收（20 项）
.\.venv\Scripts\python.exe -m etl.quality_gate                   # 只读质量门（Airflow DAG 的最终任务）
.\.venv\Scripts\python.exe -m etl.classify_products             # 任务3：产品页面分类（623 个有标题产品）
.\.venv\Scripts\python.exe -m etl.dedupe_reviews                # 任务8：逻辑评论去重与 ReviewMapping
.\.venv\Scripts\python.exe -m tests.evaluate_annotations        # 200 对人工标注的 P/R/F1 评分
.\.venv\Scripts\python.exe -m etl.parse_reviews --input tests/fixtures/reviews.txt.gz --output data/sample --batch-size 4
```

## Airflow 编排与答辩演示

- DAG 文件：[dags/](dags/)：`amazon_movies_enrichment`（增量证据导入与实体集成）、`amazon_movies_full_replay`（全量文件复跑、断点恢复和精确对账，不清空生产库）与 `amazon_movies_empty_db_acceptance`（空库固定样本端到端验收）。三者均手动触发；任务间只传 `dag_run.run_id`（经环境变量写入 `etl_run.counters.orchestrator_run_id` 与报告子目录），不传数据集。
- 独立运行环境：[docker-compose.airflow.yml](docker-compose.airflow.yml) + [docker/airflow/Dockerfile](docker/airflow/Dockerfile)：Airflow 元数据库与 ETL 主库均位于宿主 PostgreSQL 55432，但使用不同数据库和角色。复制 `.env.example` 为不提交的 `.env`，填入三项密码/连接配置后启动；Compose 与文档不保存真实凭据。
- 无 Docker 时可用 [tools/run_enrichment_sequence.py](tools/run_enrichment_sequence.py) 按 DAG 顺序在本地执行同一任务链（含 `--fail-after` 失败演练）。
- 爬虫任务单独入 `crawler_pool`（Airflow UI → Admin → Pools，slots=1），不与实体处理共用并发队列。

恢复演示使用新的输出目录：

```powershell
python -m etl.parse_reviews --input tests/fixtures/reviews.txt.gz --output data/recovery --batch-size 4 --max-batches 1
python -m etl.parse_reviews --input tests/fixtures/reviews.txt.gz --output data/recovery --batch-size 4
```

重复第二条命令不会增加已提交批次或改变记录 ID。`--max-batches` 是主动停止点；测试同时模拟了遗留未提交批次。
输出 `summary.json` 必须满足读取数等于有效数加隔离数；`complete=false` 表示尚未证实读取到文件末尾。

全量文件使用同一入口：

```powershell
python -m etl.parse_reviews --input data/raw/movies.txt.gz --output data/parsed/amazon-v1 --batch-size 10000 --source-url https://snap.stanford.edu/data/movies.txt.gz
```

此 URL 是下载来源记录参数，命令本身不下载。下载时间须由下载阶段提供，解析器不会把文件观察时间冒充下载时间。

## 三项已确定的接口

1. `sql/schema.sql`：初始版本 `001`，仅对空数据库执行一次；有事务保护，包含主外键、约束、索引和版本记录。后续变更用迁移，不删除已有数据库。
2. `etl/parse_reviews.py`：输入 `.txt` 或 `.gz`，输出不可变批次目录。每批包含 `valid.jsonl`、`quarantine.jsonl`、`meta.json`；来源清单与累计报告在输出根目录。
3. `tests/fixtures/`：固定教学样本、期望统计、后续集成场景及确定性构建器。样本不是线上采集数据，不计入全量成果或独立匹配评价集。

每个 JSONL 记录包含完整来源 ID、解压后记录序号与行范围、原始字节 Base64、原文哈希、字段原值、规范值、处理状态及错误列表。
来源 ID 使用完整文件 SHA-256 加一开始的记录序号；相同内容的两个原始记录仍有不同 ID。

## PostgreSQL 建库与装载

现有 Docker 配置仅自动执行 `schema.sql`，不再将检查和查询脚本当初始化脚本。仅数据库数据目录为空时自动初始化。
现有 Docker 启动方式见 `docker/README.md`。已有数据库应先备份并检查是否为空，再手动执行建表脚本。

```powershell
python -m pip install -r requirements.txt
# 在本机设置 ETL_DATABASE_URL 环境变量，值为自己的 PostgreSQL 连接串；不要提交凭据。
python -m etl.load_reviews --input data/sample
```

`requirements.txt` 已锁定实际数据库联调使用的驱动与时区依赖版本。
数据库加载每批在一个事务中写来源、原始评论、隔离记录、产品清单和进度，失败整批回滚。
重复加载依据检查点跳过已提交批次，并检查批次哈希；逻辑评论去重不会在此阶段擅自执行。
运行 `sql/checks.sql` 可核对数量、产品清单及隔离一致性。

装载入口已采用暂存表 COPY 后集合写入，兼容普通和 gzip 批次。样本数据库事务恢复测试已通过，全量性能与数量需以运行结果为准。

## 样本验收口径

固定样本共 12 条，9 条有效、3 条隔离；11 个 ASIN、6 个非空用户 ID。
第 1、2 条内容相同但原始记录不同，应全部保留；逻辑去重留待任务 8。
第 10、11、12 条分别覆盖评分越界、票数分子大于分母和非法 UTF-8。
另含空用户、中文、正文冒号、多行正文、CRLF、末尾无换行、0/0 票数与 UTC 时间转换。

`integration_cases.json` 为后续集成实现定义跨版本、翻拍、非电影、合集、缺失日期、来源冲突、人物别名和采集失败的输入与预期。
目前这些场景尚未接入实体匹配程序，也不是人工标注的电影/人物各 100 对评价集。

## 恢复与资源边界

- 批次先写 `.pending-batch`，完成后在同一文件系统重命名为正式目录。恢复时核验已提交文件哈希，忽略并重建未提交批次。
- 同一输出目录只允许一个写入进程；强制终止可能遗留 `.writer.lock`。确认对应进程已退出后，才能删除该输出目录内的锁文件再恢复。
- gzip 恢复会从头解压并跳过已提交记录，保证正确但不能常数时间跳转；后续可增加分片原始文件优化。
- 更换输入、规则版本或批大小必须用新输出目录；当前原始解析表对每个文件记录保存一个解析版本，规则升级需明确迁移或版本化重建策略。
- 内存随批大小及单条评论大小变化；原文 Base64 与字段输出会增加磁盘占用。尚未执行全量数据，因此没有实测资源估计。
- 原始字节不变，规范文本统一换行；编码异常严格隔离，绝不默默丢弃字节。
- 基于空白行划分记录，字段前缀解析；若来源包含未转义空白段落，须先检查真实格式并更新规则版本，不能悄悄重解释记录。
- 数据库泛型实体 ID、血缘有向无环性和最终字段证据完整性仍需后续质量作业检查；初始建表不等于全套业务校验已完成。

数据模型见 [ER图](docs/ER图.md) 与 [字段字典](docs/字段字典.md)。
