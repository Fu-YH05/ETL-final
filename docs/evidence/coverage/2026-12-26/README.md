# 外部商品目录补全实验（2026-12-26）

只读实验：未修改 `public.product_edition`、未修改 `bulk_release_v3`、未写入任何 `confirmed`。
新增标题一律只作为"候选标题证据"，仍须 IMDb 匹配与人工复核。机器可读结果见 [summary.json](summary.json)，逐商品明细见 [new-title-products.csv](new-title-products.csv)。

> **历史记录，以下为初版宽口径实验。** 答辩与验收请使用[严格规则复算与历史回测](v2/README.md)。初版曾将标题相同或合并后唯一视为作品一致，现已撤回该算法的结论。逐源独立匹配后，同一作品为 1,294 / 8,290（15.61%）。初版 19,076 个宽口径商品不计入正式电影。四源并集为 149,503 个商品。

## 结论摘要

1. 两个新目录把 143,264 个无候选标题商品中的 **60,944 个（42.5%）** 补出了标题，覆盖 **3,189,562 条有效评论（该层 6,075,015 条的 52.5%）**；四源联合命中 149,503 / 231,823（64.5%）。
2. **2023 的有效路径是 `parent_asin`，不是 `asin`**：`asin` 直接命中 0 个，`parent_asin` 命中 128,705 个。原始 SNAP ASIN 在 2023 元数据里扮演"父商品"，2023 的子商品挂在它下面。
3. 60,944 个新标题商品中，宽口径（计入 `short`/`tvMovie`/`video`/`tvSpecial`）收敛到唯一电影的有 19,076 个；按与 V3 一致的**严格口径**（类型必须为 `movie`、唯一作品、无年份冲突或剧集标志）为 **8,512 个商品、6,073 部作品、299,958 条有效评论**，去重后 73,000 条评论身份不在 V3 中；另有 **25,069 个（41.1%）零 IMDb 匹配**。严格口径的分层、增量、时间异常与历史回测见 [v2/README.md](v2/README.md)，其结论优先于本目录。
4. **口径负结果**：若把 IMDb `tvEpisode` 也算 TV 证据，`Cars`、`Iron Man`、`Food, Inc.` 这些电影会被误判成"电影与 TV 冲突"。排除单集后，冲突由 20,452 降到 6,177，唯一电影由 12,117 升到 19,076。**TV 证据只能取 `tvSeries`/`tvMiniSeries`。**
5. 零匹配不是终点：`Cars: Gift Set`、`Iron Man ... 2 Pack DVD Set`、`True Blood: Season 1 (Blu-ray/DVD Combo)` 这类标题没有被现有归一化剥掉版本后缀。仅剥离尾部噪声词，就能再收敛 698 个唯一电影（仅作上限估计，未进主口径）。

## 数据源与校验值

| 数据源 | 路径 | 大小（字节） | SHA-256 |
|---|---|---:|---|
| 2006 SNAP amazon-meta | `data/external/amazon2006_meta.txt.gz` | 210,807,517 | `c3f21ed369cf859c8f97c9249532a957a52e00101339077dd564eca51483c232` |
| 2023 Amazon Reviews | `data/external/amazon2023_meta_Movies_and_TV.jsonl` | 1,285,744,674 | `beb82feef266bfa6d2e279903fd823a8b3b9c065059e1048226d0b74dc16b47d` |

- 2006 源：`https://snap.stanford.edu/data/bigdata/amazon/amazon-meta.txt.gz`，Last-Modified `2005-09-11`，全量 548,552 个商品（542,684 有条目名），覆盖 Amazon 当时全部类目。
- 2023 源：McAuley Lab `Amazon-Reviews-2023` 的 `meta_Movies_and_TV.jsonl`。**该文件是裸 JSONL，不是 gzip 容器**（首字节 `7b 22 6d 61...`，`Content-Encoding` 为空，`Accept-Ranges: bytes`），因此任意分片可独立解析，不需要"分片解压"假设。实测下载 3.24 MiB/s，全量 1,226 MiB 用时约 7 分钟。
- 校验值证据：[amazon2006_meta.txt.gz.download.json](amazon2006_meta.txt.gz.download.json)、[amazon2023_meta_Movies_and_TV.jsonl.download.json](amazon2023_meta_Movies_and_TV.jsonl.download.json)。

## 口径与参数

| 项 | 值 |
|---|---|
| 目标总体 | `product_edition.classification='pending'` 且 `classification_evidence->>'basis'='untitled_not_inspected'` |
| 待确认商品 | 231,823 |
| 其中已有候选标题（2014/2018） | 88,559（唯一标题 73,656 + 冲突标题 14,903） |
| 其中无候选标题 | 143,264（有效评论 6,075,015） |
| 电影类型 | `movie, short, tvMovie, tvSpecial, video`（沿用 `classify_products.MOVIE_TYPES`） |
| TV 证据类型 | `tvSeries, tvMiniSeries`（**不含 `tvEpisode`**） |
| 年份约束 | IMDb `startYear ≤ 2013`；候选标题自带年份时要求年份一致 |
| 标题归一化 | `etl.enrich_catalog.title_parts` + `etl.parse_reviews.norm` |
| 评论身份 | `md5(reviewer_id\|text_norm_hash\|review_time_unix\|score)`，仅有效评论（`cardinality(validation_errors)=0`） |

历史转化率的分母修正：T1 主标题 9,806 / 88,559 = **11.07%**；含 `title.akas` 10,806 / 88,559 = **12.20%**。两层候选（唯一 + 冲突）都在这 88,559 内。

## 四数据源对照

| 指标 | 2014 目录 | 2018 目录 | 2006 SNAP | 2023 Reviews | 联合（2006∪2023） |
|---|---:|---:|---:|---:|---:|
| 命中待确认商品数 | 56,872 | 61,754 | 28,887 | 128,705 | 149,503（四源） |
| 新增标题商品数 | 0（基线） | 0（基线） | 12,120 | 57,114 | 60,944 |
| 新增标题覆盖有效评论 | — | — | 575,577 | 3,108,459 | 3,189,562 |
| 有任一 IMDb 候选 | — | — | 8,076 | 34,082 | 35,875 |
| 收敛为唯一电影 | — | — | 4,150 | 17,973 | 19,076 |
| 唯一剧集 | — | — | 105 | 690 | 713 |
| 电影与剧集冲突 | — | — | 1,515 | 5,933 | 6,177 |
| 多作品歧义 | — | — | 2,127 | 8,771 | 9,123 |
| 仅剧集单集/其他类型 | — | — | 179 | 715 | 786 |
| 零 IMDb 匹配 | — | — | 4,044 | 23,032 | 25,069 |
| 标题冲突（同源多版本） | — | — | — | — | 2,584 |

联合去重：2006 与 2023 重叠 8,290 个商品；仅 2006 有 3,830 个；仅 2023 有 48,824 个。2023 的新增商品中 57,114 个**全部**来自 `parent_asin` 路径。

2023 目录本身的结构性问题：748,224 条记录里只有 434,222 条有 `title`（58.0%），314,002 条标题为空；`main_category` 以 `Movies & TV` 359,939、空值 36,338、`Prime Video` 35,130 为主，说明它包含大量数字商品。

## 新增标题的商品身份（60,944 个）

| 状态 | 商品 | 有效评论 | 含义 |
|---|---:|---:|---|
| `unique_movie` | 19,076 | 1,118,972 | 候选标题只收敛到一部电影类作品，可作为候选层 |
| `multi_movie_ambiguous` | 9,077 | 709,673 | 收敛到多部电影，标题不足以定身份 |
| `movie_series_conflict` | 6,177 | 499,027 | 同时命中电影与剧集 |
| `unique_tv` | 713 | 22,973 | 只收敛到一部剧集，可用于 TV 过滤 |
| `multi_tv_ambiguous` | 46 | 864 | 多部剧集 |
| `episode_or_other_only` | 786 | 36,942 | 只有单集/其他类型证据，不判电影 |
| `zero_match` | 25,069 | 801,111 | IMDb 无匹配 |

口径敏感性：若只按 `kind='movie'` 严格统计（忽略 short/tvMovie/video/tvSpecial），有 20,919 个商品恰好只有一个 `movie` 候选，与上表 19,076 的差异来自作品类型包含范围，需在发布前统一。

## 评论口径（只算 `unique_movie`）

| 指标 | 数值 |
|---|---:|
| 电影候选商品 | 19,076 |
| 电影候选有效评论 | 1,118,972 |
| 电影候选唯一评论身份 | 455,375 |
| 其中不在现有电影池的身份 | 238,471 |
| 现有电影池唯一身份 | 527,446 |
| 现有电影有效评论 | 664,264 |

条件投影（**仅当** 19,076 个唯一电影候选全部通过复核）：电影有效评论 664,264 → 1,783,236（+68.4%），电影唯一评论身份 527,446 → 765,917（+45.2%），电影作品 15,063 → 23,775（+57.8%，含 8,712 部新作品）。这只是上限，不是已发布结论。

## 机器自检（不涉及人工标注）

脚本 [external_catalog_selfcheck.py](../../../experiments/external_catalog_selfcheck.py)，结果见 [selfcheck.json](selfcheck.json) 与 [selfcheck-detail.csv](selfcheck-detail.csv)。

| 检查项 | 结果 |
|---|---|
| 同时被 2006 与 2023 覆盖的商品 | 8,290 |
| 两源规范化标题一致 | 5,706（68.8%） |
| **两源独立匹配到同一唯一作品（严格口径）** | **1,294 / 8,290（15.61%），其中 952 个通过严格电影筛选** |
| 演职员佐证抽样 | 398 个 `unique_movie` 商品，扫描 113,663 条有效评论 |
| 候选作品主创/主演姓名出现在评论正文 | 351 个（88.2%） |
| 随机对照（换成相邻商品的作品姓名） | 44 个（11.1%），lift 77.1 个百分点 |

分层看，信号随评论量单调变化：

| 评论量层 | 商品数 | 佐证命中率 | 对照命中率 |
|---|---:|---:|---:|
| ≥100 条 | 196 | 99.5% | 21.9% |
| 10–99 条 | 112 | 92.0% | 0.9% |
| <10 条 | 90 | 58.9% | 0% |

解读：高评论量层的佐证几乎覆盖全部候选，且对照基线也有 21.9%（评论里确实常有"顺带提到别的演员"），所以真实信号应看 lift；中评论量层最干净（92.0% vs 0.9%）；低评论量层只有 58.9%，但该层评论数少（该层中位数 9 条），对覆盖率贡献有限。

**这不是查准率。** 姓名提及只能说明"评论者提到过这位演职员"，无法排除"因为喜欢某演员而评论另一部片子"这类情况。另外，早期版本把"两源标题一致"与"标题不同但落在同一作品"合并成 78.7% 的"作品级一致"，混用了标题一致性与作品一致性，该写法已停用；本目录一律以 15.61% 的严格口径为准（两源必须各自唯一指向同一个作品 ID）。两项证据合起来只说明候选层没有出现系统性错误，准确率仍未测量。

## 限制

1. **查准率未测**。T1 只用到"标题唯一 + 年份一致"，项目既定门槛是查准率 ≥95% 才发布，本轮没有做人工标注，不能声称准确率。
2. **2023 父商品路径是作品家族级，不是版本级**。子商品可能是 2023 年的数字/重发版本，标题与原 ASIN 版本未必逐字一致；本轮按"作品身份"使用，已记录 2,584 个跨来源标题冲突，冲突时保留全部候选、不做择优覆盖。
3. **2006 目录不含 IMDb 类型信息**，TV 过滤完全依赖 IMDb `titleType` + 年份；`True Blood: Season 1` 这类带季信息的标题在现有归一化下会落到零匹配（1,825 个商品的标题含季/合集显式词）。
4. **零匹配层仍有大量可回收项**：放松后缀只能救回 698 个，剩余 23,630 个需要更系统的版本后缀规则或评论正文证据。
5. 2023 目录本身缺 42% 的标题，且含大量 Prime Video 数字商品，不能把它当成物理 DVD 目录。

## 结论与下一步建议

实验证明"找新的 ASIN→标题 映射"这个方向是成立的，且 **Amazon Reviews 2023 的父商品路径是最大单一增量**（57,114 个商品、310 万条有效评论），推翻了"2023 只覆盖在售新商品、对我们没用"的预期。

建议进入下一阶段，但严格按候选层处理：

1. **本轮结论：可以不标人工标注**。机器自检显示高/中评论量层没有系统性错误（99.5% / 92.0%，对照 21.9% / 0.9%）；更有力的是 [v2 的历史回测](v2/README.md)：16,433 个 V3 电影商品中 6,665 个可重新匹配，其中 6,662 个与旧作品 ID 一致（99.955%）。两者合起来足以支撑"数据源缺口已定位并部分补齐"的报告结论；
2. 若只把结果写进报告，保持全部 `pending`，报告明确写"查准率未测量"，用双源一致率与演职员佐证描述证据强度；
3. 若确实要发布 `bulk_release_v5` 候选快照，才需要人工证据：最小方案是 40 条定向抽检（高评论量 `unique_movie` 20 + 电影/剧集冲突 20），正式方案才是 150 条分层盲标；
4. 把版本后缀剥离与"季/合集"规则作为独立规则实验，先量收益再决定是否并入；
5. 跨 ASIN 评论重合维持 P2，仅用于重复版本识别，不参与计数。

## 复算

```powershell
# 1) 下载（项目下载器，自带校验值与断点续传）
python -m etl.download --url "https://snap.stanford.edu/data/bigdata/amazon/amazon-meta.txt.gz" `
  --output "data/external/amazon2006_meta.txt.gz"
python -m etl.download --url "https://huggingface.co/datasets/McAuley-Lab/Amazon-Reviews-2023/resolve/main/raw/meta_categories/meta_Movies_and_TV.jsonl" `
  --output "data/external/amazon2023_meta_Movies_and_TV.jsonl"

# 2) 实验（只读；输出 summary.json / source-comparison.csv / new-title-products.csv）
python -m experiments.external_catalog_coverage --out "data/reports/external-catalog"

# 3) 机器自检（双源一致性 + 评论正文演职员佐证，含随机对照）
python -m experiments.external_catalog_selfcheck --out "data/reports/external-catalog-selfcheck"
```

复算 SQL、状态判定规则与参数均记录在 [summary.json](summary.json) 的 `sql`、`params`、`rule_version` 字段中。