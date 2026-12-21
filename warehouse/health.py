"""三引擎快照健康检查：manifest 与逐表实际行数必须完全一致。"""
import argparse
import json
import sys

from .backends import Neo4j, Postgres, Spark, neo_driver, spark_session
from .snapshot import TABLES


def verify(snapshot, database='etl', spark_root='hdfs://namenode:9000/warehouse',
           local_spark=False):
    postgres = Postgres(database, snapshot)
    session = spark_session('local[2]' if local_spark else None)
    spark = Spark(session, spark_root, snapshot)
    driver = neo_driver()
    neo4j = Neo4j(driver, snapshot)
    try:
        backends = {'postgres': postgres, 'spark': spark, 'neo4j': neo4j}
        manifests = {name: backend.metadata for name, backend in backends.items()}
        tokens = {name: str(meta.get('token')) for name, meta in manifests.items()}
        versions = {name: str(meta.get('version')) for name, meta in manifests.items()}
        counts = {name: {key: int(value) for key, value in (meta.get('counts') or {}).items()}
                  for name, meta in manifests.items()}
        expected = counts['postgres']
        missing = [table for table in TABLES if table not in expected]
        if missing:
            raise ValueError(f'manifest 缺少表计数: {", ".join(missing)}')
        results = {}
        for name, backend in backends.items():
            actual = backend.table_counts()
            actual = {table: int(actual[table]) for table in TABLES}
            results[name] = dict(
                token=tokens[name], version=versions[name],
                manifest_matches=counts[name] == expected,
                tables_match=actual == expected,
                rows=actual)
        consistent = (len(set(tokens.values())) == 1 and len(set(versions.values())) == 1
                      and all(item['manifest_matches'] and item['tables_match']
                              for item in results.values()))
        return dict(snapshot=snapshot, consistent=consistent, total_rows=sum(expected.values()),
                    tables=len(expected),
                    scope=dict(covers=list(TABLES),
                               note='仅基础分析快照的基础表；上映事件、上映选择与 dim_date 在 '
                                    '<快照名>-release 扩展包里单独核对'),
                    engines=results)
    finally:
        neo4j.close()
        driver.close()
        session.stop()
        postgres.close()


def main():
    parser = argparse.ArgumentParser(description='检查三引擎快照一致性')
    parser.add_argument('snapshot', nargs='?', default='bulk_release_v3')
    parser.add_argument('--database', default='etl')
    parser.add_argument('--spark-root', default='hdfs://namenode:9000/warehouse')
    parser.add_argument('--local-spark', action='store_true',
                        help='用 local[2] 读取 HDFS 快照，避免与运行中的查询服务争抢集群资源')
    parser.add_argument('--output')
    args = parser.parse_args()
    result = verify(args.snapshot, args.database, args.spark_root, args.local_spark)
    text = json.dumps(result, ensure_ascii=False, indent=2)
    print(text)
    if args.output:
        with open(args.output, 'w', encoding='utf-8') as handle:
            handle.write(text + '\n')
    return 0 if result['consistent'] else 1


if __name__ == '__main__':
    sys.exit(main())