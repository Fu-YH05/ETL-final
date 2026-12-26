# 外部目录候选复核 · 2026-12-27

本轮沿用 [12 月 26 日的候选清单](../2026-12-26/v2/new-title-products.csv)、本地演职员缓存和历史预测。两次读取原始评论，第一次生成分层与增量，第二次在验收时按商品重建身份集合，逐组计算并集及相对 V3 的差集。两次共用解析、姓名匹配和身份函数，能发现汇总错误，不能验证分类准确率。没有写入正式分类。

| 范围 | 商品 | 作品 ID | 有效评论 | 商品内去重 | 跨商品去重 | 排除 V3 后的候选新增身份 |
|---|---:|---:|---:|---:|---:|---:|
| A+ 与 A | 7,029 | 4,783 | 288,351 | 287,685 | 140,957 | 63,817 |
| 上述两层排除时间异常 | 7,024 | 4,778 | 288,212 | 287,546 | 140,818 | 63,678 |
| 严格三层 | 8,512 | 6,073 | 299,958 | 299,251 | 150,309 | 73,000 |
| 严格三层排除时间异常 | 8,488 | 6,054 | 299,319 | 298,612 | 149,688 | 72,387 |

时间异常指 UTC 首评年份比上映年份早至少两年。A 层 5 个，B 层 19 个。新旧分组使用相同的 527,446 个 V3 跨商品身份作基准。[10 组增量明细](increments.json)保留原有分组，新增 `conservative` 与 `strict_conservative`。[校验结果](checks.json)记录 V3 快照、输入哈希与校验范围。原始 [tiers.csv](../2026-12-26/v2/tiers.csv)、[异常清单](../2026-12-26/v2/chronology-review.csv)、[历史预测对照](../2026-12-26/v2/reference.csv) 和 [回测统计](../2026-12-26/v2/backtest.json) 与本地复核文件一致。

## 评论身份与目录冲突

- 本页数字仅来自 `offline-python-v1`。对有效记录取评论者、去除两端 ASCII 空格并用 Python lower 转小写的正文、Unix 秒和数值评分。缺失评论者用原文件记录号区分。商品内先去重，跨商品再合并。
- `postgres-probe-v2` 仅用于在线探查。按 PostgreSQL 的规范化正文哈希、评论者、时间和数值评分构造 JSONB 数组。缺失评论者或正文哈希时追加源文件 ID 和记录号。数据库大小写规则与 Python 可能有差异，不混用两边的身份键或统计。
- 2023 目录优先直接匹配 ASIN。仅有父商品匹配且规范化标题、年份或剧集标志冲突时，保留来源行并阻止自动晋级。复查 60,944 个候选和 19,599 个历史商品，未发现需要选择多条父商品记录的情况。

## 复现与回归

在仓库根目录运行，需具备[原始数据与本地依赖](../2026-12-26/v2/README.md)。前两条从目录重新生成全套输入。已有本地输入、历史预测、姓名缓存和新分组结果时，可单独运行 `python -B -m experiments.external_catalog_validation audit`。审计会重扫原始评论。

```powershell
python -B -m experiments.external_catalog_coverage --replay docs/evidence/coverage/2026-12-26
python -B -m experiments.external_catalog_validation all
$env:WAREHOUSE_TEST_POSTGRES='1'
python -B -m pytest -q -p no:cacheprovider
```

[全量测试](full-regression.json)共 293 项，通过 293 项，含 PostgreSQL 临时库及身份规则测试。记录中的 time 来自 JUnit，pytest 控制台总耗时 46.80 秒。[文件校验值](SHA256SUMS.txt)覆盖本目录三个 JSON。
