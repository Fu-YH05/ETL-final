# V4 候选抽样质量评估（2026-12-24）

## 样本

- A 级：全部 40 个；
- B 级：固定随机种子 `20261224` 抽取 200 个（共 9,766 个）；
- C 级：同一种子抽取 50 个（共 5,640 个）；
- 每个 ASIN 取 helpful_votes 最高的 2 条评论正文（最多 900 字符）；
- 共 290 个 ASIN；218 个有至少 2 条可读评论。

样本与标签：

- [v4-quality-sample-2026-12-24.csv](v4-quality-sample-2026-12-24.csv)
- [v4-quality-labels-2026-12-24.csv](v4-quality-labels-2026-12-24.csv)
- 复现脚本：[scripts/v4_quality_sample.py](../../../scripts/v4_quality_sample.py)

## 方法

逐条对照候选 `imdb_title/imdb_year`（C 级为 `candidate_titles`）与评论摘要/正文：

1. 候选标题词是否在评论中出现；
2. 评论中的年份、演员、导演、剧情是否与候选一致；
3. 是否出现明确的另一版本、另一年份、另一作品或非单一电影产品；
4. C 级是否仍无法在多个 `tconst` 间消歧。

本次是 **AI 辅助的抽样复核**，不是人工签字结论。标签 CSV 保留空的 `human_label` / `human_note` 字段，供组员逐条确认。

## 结果

| 层级 | 抽样数 | 标题在评论中出现 | likely_correct | possible_mismatch | product_type_review | ambiguous |
|---|---:|---:|---:|---:|---:|---:|
| A | 40 | 29 | 40 | 0 | 0 | 0 |
| B | 200 | 116 | 187 | 9 | 4 | 0 |
| C | 50 | 18 | 0 | 0 | 0 | 50 |

### A 级

40/40 的评论证据与候选一致；29/40 直接在评论中出现了候选标题。未在评论中出现标题的 11 条，也出现了对应的演员、导演、剧情或年份线索。AI 复核未发现明显冲突，但正式 confirmed 仍需人工签字。

### B 级

200 条中 187 条评论证据一致（AI 估计约 93.5%），116 条直接出现候选标题；9 条存在年份/版本/标题冲突，4 条更像音乐 DVD、动画合集或电视系列片，而不是单一电影：

| ASIN | 候选 | 复核发现 |
|---|---|---|
| 6302308178 | Trail Blazers (1953) | 评论明确写 1940 年 Republic 54 分钟黑白西部片 |
| B0010X744G | Tin Man (1983) | 评论描述 2007 年 SciFi 迷你剧/《绿野仙踪》续作 |
| B00005M2D3 | The Fear Chamber (2009) | 评论描述 1968 年 Karloff 电影，候选年份可能为再版年 |
| B00596767A | Manfred (1993) | 评论主要讨论 Schumann 音乐会表演，不是 1993 年电影 |
| 6302728673 | Body Language (2011) | 评论提到 2000 年及 Heather Locklear，版本/年份需核 |
| B00004W1ZR | Deadly Game (1982) | 评论提到 1994 年及别名 Hide and Seek / Catch Me If You Can |
| B002MH51P8 | The Unholy Order (2009) | 评论正文出现“Livestock”，候选标题可能错误 |
| B0053TWW4K | The Bachelor Party (1957) | 评论描述 Nate Holden 表演场地的 90 分钟现场录制，更像舞台录像 |
| B004A90A3E | The Return of the Native (2010) | 评论提到 2000 年 Thomas Hardy 改编版本 |

需要单独做商品类型复核的 4 条：

| ASIN | 候选 | 问题 |
|---|---|---|
| B000HDRB98 | Lil Boosie Bad Azz the DVD (2006) | 评论明确是音乐 DVD/CD，不是电影 |
| B0002S64UA | Walt Disney Treasures Mickey Mouse in Black and White Volume Two (1935) | 动画合集，不是单一电影 |
| B00000G3LF | Submarines: Sharks of Steel (1993) | Discovery Channel 6 小时电视系列片 |
| B000IB0DD0 | The History Channel Presents: The Revolution (2006) | History Channel 电视纪录片系列 |

纪录片和演唱会电影如果没有其他冲突，未自动判为错误；上表只标出音乐 DVD、动画合集、电视系列片等明显的非单一电影产品。

### C 级

50/50 仍是歧义候选。18/50 的评论中出现至少一个候选标题，但无法在多个 `tconst` 间确认；其余 32 条没有足够标题线索。歧义来源包括：

- 同一标题多个年份/版本，例如 `Let the Good Times Roll` 1973 与 1991；
- 同一作品多个 VHS 标题/`tconst`；
- 评论只谈画质、版本或演员，不足以区分年份；
- 评论明确说“不是某一版本”或“可能买错版本”。

## 结论与建议

1. A 级 40 个适合作为人工优先签字批次，AI 复核未发现冲突；
2. B 级不能直接升级为 confirmed：200 样本中已有 9 条年份/版本冲突和 4 条商品类型问题，建议先人工复核这 13 条，再从 likely_correct 中随机抽 30 条做人工确认；
3. C 级继续保留 ambiguous，不应仅凭标题写入 confirmed；需要年份、版本、别名或外部证据；
4. 本次是抽样预审，不是总体精确率证明。按 200 条 B 样本的 AI 估计 93.5% 只能作为后续人工验证的假设，不能直接外推到 9,766 个 B 候选；
5. 当前不把任何 V4 候选写为 confirmed，不修改 V3 快照。
