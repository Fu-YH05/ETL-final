# 集群五轮实验复现材料

本目录补充 `docs/evidence/federation/v3-cluster-5x.json` 对应的启动方式和运行环境。

## 文件

| 文件 | 用途 |
|---|---|
| `run_cluster_5x.ps1` | 从宿主通过现有 client 容器启动标准 Spark 集群复跑（推荐） |
| `RunPython.java` | 本次 0441cb5 实际使用的 cluster-mode Java launcher 源码（已去除凭据，按实际行为整理） |
| `cluster_driver.py` | launcher 在 worker 内启动的 Python 驱动（凭据由未提交的 `cluster_runtime_config.py` 或环境变量提供） |
| `summarize_cluster_5x.py` | 从原始 JSON 和运行元数据生成统计摘要 |

## 本次记录的实际资源与方式

- Spark 4.0.1 Standalone，2 个 worker，各 2 核，共 4 核。
- 本次运行由 cluster-mode Java launcher 在 worker 内启动 Python 驱动：launcher 占 1 核，Python 协作应用 `app-20261224153945-0002` 使用 3 个 executor 核。
- 运行参数：`mode=compare`，每策略预热 1 次、正式计时 5 轮，`--require-rows`。
- 本次 driver：`driver-20261224153941-0008`；实验结束后无活动应用、`coresused=0`。
- 运行前停止了旧单库工作台的 `Amazon Movie Warehouse` 应用（`app-20261224112827-0000`，4 核）。
- JDK 21.0.13.1+2、PySpark 4.0.1、HDFS 快照根 `hdfs://namenode:9000/warehouse`。
- 完整记录：`docs/evidence/federation/cluster-5x-run-metadata.json`。

本次 0441cb5 的测量在 Windows 宿主上无法直连 Docker 内的 worker/DataNode，因此使用 `RunPython.java` 在 worker 内启动 Python 驱动；
Java 代码由 JDK 21 以 `--release 17` 编译，并在运行期间从宿主 HTTP 服务下载 `cluster_driver.py`、`pyfiles.zip` 和 `native.zip`。
这不是日常运行方式，标准集群复跑请用下面的脚本。

## 标准复跑步骤

1. 在仓库根目录启动完整 Docker warehouse stack，确保两个 Spark worker 在线；暂时停止工作台占用的 Spark 应用，避免抢占核心。
2. 在仓库根目录执行：

```powershell
powershell.exe -NoProfile -ExecutionPolicy Bypass -File experiments\federation_cluster\run_cluster_5x.ps1 -ExecutorCores 4 -ProjectName etl
```

脚本通过 Compose 标签查找 `etl` 项目的 client 容器，自动把当前仓库根目录映射到容器路径；因此从当前独立集成目录运行时自动使用 `/opt/etl/.tmp_v3_review`，正式合并后从主仓库运行则使用 `/opt/etl`。
也可以显式传入 `-Container etl-client-1`、`-ContainerRepoPath /opt/etl/.tmp_v3_review` 或 `-ProjectName`。
脚本不会依赖宿主 shell 的 `WAREHOUSE_*` 密码环境，也不调用 `docker compose`，而是直接使用已运行容器内的环境。
`-CheckOnly` 只执行容器、代码目录、数据库快照、协作模块和 Spark 空闲状态检查。

脚本会拒绝覆盖已有结果，成功后默认写出原始结果和同名 `.metadata.json` 运行元数据。
如果要用与本次记录相同的查询核心上限，追加 `-ExecutorCores 3`；标准客户端路径的 driver 在客户端容器中，不占集群核心。

3. 用独立复算脚本复核新文件（在仓库根目录用模块方式运行，避免 `ModuleNotFoundError: warehouse`）：

```powershell
python -m experiments.federation_oracle `
  --evidence docs/evidence/federation/v3-cluster-5x-reproduced.json `
  --output docs/evidence/federation/independent-oracle-cluster-5x-reproduced.json
```

如果当前集成目录没有未跟踪的 `.local/database.json`，先设置 `$env:ETL_DSN='postgresql://etl:<password>@127.0.0.1:55432/etl'`，或从原工作区复制该未跟踪文件。

4. 从新结果生成独立统计摘要；不要覆盖已归档的 `cluster-5x-summary.json`：

```powershell
python -m experiments.federation_cluster.summarize_cluster_5x `
  --evidence docs/evidence/federation/v3-cluster-5x-reproduced.json `
  --metadata docs/evidence/federation/v3-cluster-5x-reproduced.metadata.json `
  --output docs/evidence/federation/v3-cluster-5x-reproduced-summary.json
```

摘要脚本从本次元数据的 `execution_mode` 读取运行方式，不再固定标记为 Java launcher；中位数使用 `statistics.median`，偶数轮可正确插值，单轮时 `stdev_ms` 为 `null`。统计输出默认拒绝覆盖，确需重写已有文件时显式加 `--force`。

`cluster_driver.py` 的凭据不写入仓库：实际运行使用一个未跟踪的 `cluster_runtime_config.py`，其中提供 `ETL_DSN`、`NEO4J_URI`、`NEO4J_PASSWORD`；也可以改用环境变量。默认 workload 已固定在驱动源码中，并与 `config/federation_workload.json` 的六个默认用例一致。
驱动只有六个用例全部 `accepted=true`、24 个结果组齐全且结果上传成功时才以状态码 0 退出；任一策略失败、结果不完整或上传失败都返回非零。

2026-12-25 已从当前集成目录用该脚本实际试跑 1 轮，6 个用例全部接受、24/24 独立复算通过；见 [复现脚本试跑记录](../../docs/evidence/federation/reproduction-smoke-20261225.md)。该记录仅用于验证工具，不作性能结论。
