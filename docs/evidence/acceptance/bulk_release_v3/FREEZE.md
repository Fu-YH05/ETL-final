# V3 冻结记录（2026-12-24）

## 冻结对象

- 快照：`bulk_release_v3`
- 快照 token：`4ec836e5-cda4-48a9-ad6f-f6824b35929b`
- 三引擎验收：31/31 `complete=true`、`consistent=true`
- 正式质量门：17/17
- 自动化测试：217 passed（启用 PostgreSQL 集成测试；不启用时 216 passed, 1 skipped）
- 同规则幂等性：S1/S2 的 9 张业务表 `identical=true`

## 冻结文件

- [frozen-baseline-sha256.json](frozen-baseline-sha256.json)：V3 配置、验收 JSON、manifest、健康检查和性能 JSON 共 10 个工作区文件摘要；
- [final-freeze-2026-12-24.json](final-freeze-2026-12-24.json)：最终工作区的代码、测试、关键证据、报告和 V3 文件共 45 个 SHA-256 摘要，同时记录 Git HEAD 与工作区哈希；
- 当前 Git HEAD：`f9bf5fe3463290c9be4429b78f54bdd507df4def`。

## 冻结状态

这是**工作区冻结**。正式 Git commit/tag 由组员在提交前完成；`final-freeze-2026-12-24.json` 记录的是本次复核后的工作区状态，不冒充已提交版本。V3 数据、查询配置和验收 JSON 没有在本轮改动；本轮新增/修改的是重放分类、实体保护、溯源统计、幂等性/评论重合实验和质量评估。

正式提交前建议：

1. 执行 `git add` 并核对 `docs/交付清单.md`；
2. 创建提交后，再生成一次 `final-freeze`（将 `git_head` 更新为新提交）并归档；
3. 不要修改 `bulk_release_v3` 的快照 token、V3 查询配置或 31 个验收用例结果。
