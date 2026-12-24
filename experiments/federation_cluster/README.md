# 集群五轮实验复现材料

本目录补充 `docs/evidence/federation/v3-cluster-5x.json` 对应的启动方式和运行环境。

## 文件

| 文件 | 用途 |
|---|---|
| `run_cluster_5x.ps1` | 在现有 `etl-client-1` 容器内启动标准 Spark 集群复跑（推荐） |
| `RunPython.java` | 本次 0441cb5 实际使用的 cluster-mode Java launcher 源码（已去除凭据，按实际行为整理） |
| `cluster_driver.py` | launcher 在 worker 内启动的 Python 驱动（凭据由未提交的 `cluster_runtime_config.py` 或环境变量提供） |
| `summarize_cluster_5x.py` | 从原始 JSON 生成 `cluster-5x-summary.json` 的统计脚本 |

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
powershell.exe -ExecutionPolicy Bypass -File experiments\federation_cluster\run_cluster_5x.ps1 -ExecutorCores 4
```

该脚本在 `etl-client-1` 内以 `mode=compare`、5 轮、`--require-rows` 运行 `warehouse.federation`，输出到 `docs/evidence/federation/v3-cluster-5x-reproduced.json`。
如果要用与本次记录相同的查询核心上限，追加 `-ExecutorCores 3`；标准客户端路径的 driver 在客户端容器中，不占集群核心。

3. 用独立复算脚本复核新文件：

```powershell
python experiments\federation_oracle.py --evidence docs\evidence\federation\v3-cluster-5x-reproduced.json --output docs\evidence\federation\independent-oracle-cluster-5x-reproduced.json
```

4. 如需从新结果生成统计摘要，复制/更新 `docs/evidence/federation/cluster-5x-run-metadata.json` 中的应用和资源记录后运行：

```powershell
python experiments\federation_cluster\summarize_cluster_5x.py --evidence docs\evidence\federation\v3-cluster-5x-reproduced.json --metadata docs\evidence\federation\cluster-5x-run-metadata.json --output docs\evidence\federation\cluster-5x-summary.json
```

`cluster_driver.py` 的凭据不写入仓库：实际运行使用一个未跟踪的 `cluster_runtime_config.py`，其中提供 `ETL_DSN`、`NEO4J_URI`、`NEO4J_PASSWORD`；也可以改用环境变量。默认 workload 已固定在驱动源码中，并与 `config/federation_workload.json` 的六个默认用例一致。
