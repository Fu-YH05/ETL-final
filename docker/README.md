# 本地 Docker 环境说明

架构：**WSL2 Ubuntu 22.04（发行版已迁移至 F:\WSL\Ubuntu2204）+ Docker Engine（无 Docker Desktop）**。
Docker 引擎数据（镜像/容器/卷）位于 WSL 发行版 vhdx 内（F 盘）；项目数据卷全部挂载在 F:\ETL\docker-data\。

## 启动 PostgreSQL

```bash
# Windows 终端进入 WSL
wsl -d Ubuntu-22.04
cd /mnt/f/ETL/docker
docker compose up -d
docker compose ps          # 等待 healthy
psql -h localhost -U etl -d etl   # 默认密码见 .env（本地开发用）
```

- 首次启动会自动执行 `F:\ETL\sql\` 下的建表脚本（`/docker-entrypoint-initdb.d`，仅空数据目录时运行一次）。
- 数据目录：`F:\ETL\docker-data\postgres`（容器内 `/var/lib/postgresql/data`）。
- 重置数据库：`docker compose down -v` 后删除 `F:\ETL\docker-data\postgres` 再 `up`（会重新执行初始化脚本）。
- 从 Windows 侧连接：`localhost:5432`（WSL 已配置 mirrored 网络模式）。

## 注意事项

- 数据卷在 NTFS（/mnt/f，drvfs）上，写入性能低于 ext4；对 7.9M 行批量 COPY 装载约多花若干分钟，可接受。
- Docker 开机不会自动随 WSL 启动：`wsl -d Ubuntu-22.04 -- service docker start`（已配置 systemd 后为 `systemctl start docker`）。
- Airflow 编排层按 PPT P44 建议延后接入（正确性确定后再加），届时另建 `docker-compose.airflow.yml`。

## 备份与恢复

- 全库导出：`docker exec etl-postgres pg_dump -U etl -d etl -Fc > F:\ETL\docker-data\backup\etl.dump`
- WSL 发行版整机备份：`wsl --export Ubuntu-22.04 F:\WSL\Ubuntu2204-backup.tar`（迁移前的原始 tar 备份保留在 F:\WSL\，确认一切正常后可删除）
