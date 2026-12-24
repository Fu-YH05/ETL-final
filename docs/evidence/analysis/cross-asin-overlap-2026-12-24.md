# 跨 ASIN 评论重合实验（2026-12-24）

## 问题

Top 100 高评论量、无标题、待确认 ASIN 是否共享同一组评论？如果共享，能否据此恢复它们对应的电影身份？能增加多少电影覆盖和唯一评论？

## 数据与方法

- 样本：`top100-pilot.csv` 的 100 个 ASIN，共 85,287 条 raw review；
- 评论身份：`reviewer_id + text_norm_hash + review_time_unix + score`，**不包含 ASIN**；
- 同一 ASIN 内也使用相同身份；`review-dedup-v2` 的 `logical_review_id` 包含 ASIN，不能用于跨 ASIN 重合，因此本实验单独构造跨 ASIN 身份；
- 对 4,950 个 ASIN 对计算交集、containment 和 Jaccard；
- 将 Jaccard ≥ 0.9 的边组成连通分量；
- 将每个分量与 16,433 个正式电影 ASIN 的评论身份匹配，containment ≥ 0.5 且只命中一个电影实体视为“强匹配候选”。

数据检查：85,287 条全部有 reviewer 和 text_norm_hash；13,756 个不同 text hash，13,763 个不同跨 ASIN 身份。仅按文本 hash 的敏感性检查也得到同样的 907 个正重合对、437 个高重合对和 16 个分量。

## 总体结果

| 指标 | 结果 |
|---|---:|
| Top 100 ASIN | 100 |
| raw reviews | 85,287 |
| 跨 ASIN 唯一评论身份 | 13,763 |
| 跨 ASIN 重复 raw reviews | 71,524（83.9%） |
| 至少共享 1 条评论的 ASIN 对 | 907 |
| Jaccard ≥ 0.9 的 ASIN 对 | 437 |
| Jaccard ≥ 0.9 的连通分量 | 16 |
| 分量大小 | 18, 12, 11, 10, 10, 8, 6, 5, 4, 4, 3, 3, 2, 2, 1, 1 |
| 强匹配到唯一正式电影的分量 | 8 |
| 强匹配分量中的 ASIN | 64 |
| 强匹配的正式电影实体 | 8 |
| 强匹配分量的 raw reviews | 54,874 |
| 强匹配分量的唯一评论身份 | 6,881 |
| 强匹配分量的组内重复 raw reviews | 47,993（87.5%） |
| 相对匹配电影已确认评论池的新增唯一评论 | 9 |
| 没有强匹配的 ASIN | 36 |

## 8 个强匹配分量

| 正式电影 | 分量 ASIN 数 | raw reviews | 唯一评论身份 | 组内重复 | 新增唯一评论 |
|---|---:|---:|---:|---:|---:|
| The Polar Express | 12 | 10,380 | 863 | 9,517 | 0 |
| Harry Potter and the Deathly Hallows: Part 1 | 11 | 9,152 | 832 | 8,320 | 0 |
| The Departed | 10 | 8,470 | 842 | 7,628 | 0 |
| Harry Potter and the Order of the Phoenix | 10 | 8,260 | 822 | 7,438 | 0 |
| Cars | 8 | 7,218 | 910 | 6,308 | 9 |
| Iron Man | 6 | 5,547 | 924 | 4,623 | 0 |
| Indiana Jones and the Kingdom of the Crystal Skull | 5 | 4,115 | 822 | 3,293 | 0 |
| Fireproof | 2 | 1,732 | 866 | 866 | 0 |
| **合计** | **64** | **54,874** | **6,881** | **47,993** | **9** |

这 8 个电影实体都已存在于 16,433 个正式电影商品映射中。强匹配分量的唯一评论池几乎完全被对应正式电影的已确认评论池覆盖；Cars 分量只有 9 条新增唯一评论。

## 没有强匹配的 36 个 ASIN

- 其中最大的分量有 18 个 ASIN、14,922 条 raw review、829 个唯一评论身份，组内重复 14,093 条，但没有唯一正式电影强匹配；
- 其余 18 个 ASIN 分布在 7 个较小分量或单例中；
- 这些分量可能包含剧集、合集或尚未确认的电影，不能仅凭评论重合自动归类为电影；
- 18-ASIN 分量与早期 Top100 试点中“只取 3 条评论时 100 个 ASIN 只有 16 组不同正文组合”的观察一致，说明高重合不仅出现在电影版本，也出现在非电影商品。

## 解释与限制

1. **Top 100 的主要问题是重复商品版本，不是新电影。** 64 个 ASIN 的评论池与 8 个已确认电影强匹配，但没有新增电影实体；新增唯一评论只有 9 条。
2. **评论重合是候选信号，不是自动确认规则。** 64 个 ASIN 仍应保持 pending；需要人工核对商品标题/版本或独立来源后才能写入正式映射。
3. **跨 ASIN 评论重复量很大。** Top 100 的 85,287 条 raw review 只有 13,763 个跨 ASIN 身份；8 个强匹配分量的 54,874 条 raw review 只有 6,881 个唯一身份。当前 `review-dedup-v2` 按 ASIN 分组，不会折叠这些跨 ASIN 重复。
4. **下一步应扩展到 Top 1000。** 重点不是继续在 Top 100 内寻找新电影，而是估计 64/100 的强匹配比例是否稳定，并对 18-ASIN 这类非电影/未确认分量做人工抽样。

## 证据

- [cross-asin-overlap-2026-12-24.json](cross-asin-overlap-2026-12-24.json)
- [cross-asin-overlap-2026-12-24-pairs.csv](cross-asin-overlap-2026-12-24-pairs.csv)
- [cross-asin-overlap-2026-12-24-groups.csv](cross-asin-overlap-2026-12-24-groups.csv)
- 复现脚本：[scripts/cross_asin_overlap.py](../../../scripts/cross_asin_overlap.py)
