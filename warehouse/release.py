"""把上映时间三张表从 PostgreSQL 导出为交换文件，并发布到 Spark 与 Neo4j。

基础 8 张表的交换文件由 `warehouse.snapshot export` 生成，本模块只补上映维度与证据，
写入 `<snapshot>-release/` 目录，避免改动已冻结的 v2 交换文件与 manifest 版本。
"""
import argparse
from datetime import date, datetime
from decimal import Decimal
import hashlib
from itertools import islice
import json
from pathlib import Path
from uuid import uuid4

from psycopg import connect
from psycopg.rows import dict_row

from etl.local_db import dsn
from warehouse.backends import location, neo_database, neo_driver, spark_session
from warehouse.snapshot import attach, manifest, schema_name

TABLES = {
    'dim_date': ('date_key:i full_date calendar_year:i calendar_month:i calendar_quarter:i '
                 'half_year:i day_of_month:i day_of_year:i iso_week:i iso_year:i iso_weekday:i '
                 'weekday_name is_weekend:b is_leap_year:b month_start month_end '
                 'quarter_start quarter_end'),
    'movie_release_event': ('release_event_id movie_id imdb_id wikidata_qid statement_id '
                            'date_precision release_decade:i release_year:i release_month:i '
                            'release_date date_key:i location_entity location_label location_type '
                            'country_code jurisdiction_entity release_type source_name source_url '
                            'source_batch:i retrieved_at confidence:d rule_version'),
    'movie_release_selection': ('movie_id rule release_event_id selected_value date_precision '
                                'is_primary:b year_conflict_type entity_match_status rule_version'),
}


def exchange_dir(root, snapshot):
    return Path(root) / f'{snapshot}-release'


def serialize(value):
    if isinstance(value, (date, datetime)):
        return value.isoformat()
    if isinstance(value, Decimal):
        return float(value)
    return value


ORDER = {'dim_date': 'date_key', 'movie_release_event': 'release_event_id',
         'movie_release_selection': 'movie_id, rule'}


def export(database, snapshot, root):
    schema_name(snapshot)
    target = exchange_dir(root, snapshot)
    if target.exists():
        raise FileExistsError(target)
    target.mkdir(parents=True)
    metadata = dict(snapshot=snapshot, tables={}, sha256={})
    with connect(dsn(database), connect_timeout=10) as conn:
        attach(conn, snapshot)
        metadata['token'] = manifest(conn)['token']
        metadata['rule_version'] = conn.execute(
            'SELECT max(rule_version) FROM movie_release_selection').fetchone()[0]
        for table in TABLES:
            digest = hashlib.sha256()
            count = 0
            with (conn.cursor(name=f'export_{table}', row_factory=dict_row) as cursor,
                  (target / f'{table}.jsonl').open('wb') as handle):
                cursor.execute(f'SELECT * FROM {table} ORDER BY {ORDER[table]}')
                for row in cursor:
                    line = (json.dumps({key: serialize(value) for key, value in row.items()},
                                       ensure_ascii=False) + '\n').encode('utf-8')
                    handle.write(line)
                    digest.update(line)
                    count += 1
            metadata['tables'][table] = count
            metadata['sha256'][table] = digest.hexdigest()
    (target / 'manifest.json').write_text(json.dumps(metadata, ensure_ascii=False, indent=2),
                                          encoding='utf-8')
    return metadata


def read_exchange(root, snapshot):
    schema_name(snapshot)
    path = exchange_dir(root, snapshot)
    metadata = json.loads((path / 'manifest.json').read_text(encoding='utf-8'))
    if metadata['snapshot'] != snapshot:
        raise ValueError('交换目录中的快照名不匹配')
    for table in TABLES:
        digest = hashlib.sha256()
        with (path / f'{table}.jsonl').open('rb') as handle:
            for block in iter(lambda: handle.read(1024 * 1024), b''):
                digest.update(block)
        if digest.hexdigest() != metadata['sha256'][table]:
            raise ValueError(f'交换文件校验失败 {table}')
    return path, metadata


def spark_schema(fields):
    types = {'i': 'INT', 'b': 'BOOLEAN', 'd': 'DOUBLE', '': 'STRING'}
    return ', '.join(f'{name} {types[kind]}' for name, _, kind in (field.partition(':') for field in fields.split()))


def publish_spark(spark, source, root, metadata):
    from pyspark.sql import functions as F

    snapshot = metadata['snapshot']
    target = f'{location(root)}/{snapshot}/release'
    staging = f'{target}.pending-{uuid4().hex}'
    jvm = spark.sparkContext._jvm
    path = jvm.org.apache.hadoop.fs.Path
    fs = path(target).getFileSystem(spark.sparkContext._jsc.hadoopConfiguration())
    if fs.exists(path(target)):
        (existing,) = spark.read.parquet(f'{target}/_manifest').collect()
        existing_counts = json.loads(existing.counts) if existing.counts else None
        if existing.token != metadata['token'] or existing_counts != metadata['tables']:
            raise ValueError('Spark 已有同名异源 release 快照，请使用新快照名')
        return
    try:
        for table, fields in TABLES.items():
            data = (spark.read.schema(spark_schema(fields)).option('mode', 'FAILFAST')
                    .json(f'{source}/{table}.jsonl'))
            data.coalesce(1).write.parquet(f'{staging}/{table}', compression='snappy')
            if spark.read.parquet(f'{staging}/{table}').count() != metadata['tables'][table]:
                raise ValueError(f'Spark {table} 行数与交换清单不一致')
        spark.range(1).select(
            F.lit(snapshot).alias('snapshot'), F.lit(metadata['token']).alias('token'),
            F.lit(json.dumps(metadata['tables'], sort_keys=True)).alias('counts')).write.parquet(f'{staging}/_manifest')
        context = jvm.org.apache.hadoop.fs.FileContext.getFileContext(path(target).toUri(),
                                                                     spark.sparkContext._jsc.hadoopConfiguration())
        gateway = spark.sparkContext._gateway
        options = gateway.new_array(jvm.org.apache.hadoop.fs.Options.Rename, 1)
        options[0] = jvm.org.apache.hadoop.fs.Options.Rename.NONE
        context.rename(path(staging), path(target), options)
    finally:
        if fs.exists(path(staging)):
            fs.delete(path(staging), True)


NODE_EVENT = '''
UNWIND $rows AS row
MATCH (m:Movie {snapshot:$snapshot, movie_id:row.movie_id})
MERGE (e:ReleaseEvent {snapshot:$snapshot, release_event_id:row.release_event_id})
SET e += row
MERGE (m)-[:HAS_RELEASE_EVENT]->(e)
REMOVE e.movie_id
'''
NODE_DATE = '''
UNWIND $rows AS row
MERGE (d:Date {snapshot:$snapshot, date_key:row.date_key})
SET d += row
'''
LINK_SELECTION = '''
UNWIND $rows AS row
MATCH (m:Movie {snapshot:$snapshot, movie_id:row.movie_id})
MATCH (e:ReleaseEvent {snapshot:$snapshot, release_event_id:row.release_event_id})
MERGE (m)-[r:SELECTED_RELEASE {rule:row.rule}]->(e)
SET r.is_primary = row.is_primary
'''
LINK_DATE = '''
UNWIND $rows AS row
MATCH (e:ReleaseEvent {snapshot:$snapshot, release_event_id:row.release_event_id})
MATCH (d:Date {snapshot:$snapshot, date_key:row.date_key})
MERGE (e)-[:ON_DATE]->(d)
'''


def batches(path, size=1000):
    with path.open(encoding='utf-8') as handle:
        rows = map(json.loads, handle)
        while batch := list(islice(rows, size)):
            yield batch


def publish_graph(driver, exchange, metadata):
    """导入上映事件、日期节点与两类电影关系，并逐项验收后才标记 release_ready。"""
    snapshot = metadata['snapshot']
    events_file = exchange / 'movie_release_event.jsonl'
    expected = dict(events=metadata['tables']['movie_release_event'],
                    dates=metadata['tables']['dim_date'], selection=0, on_date=0)
    with events_file.open(encoding='utf-8') as handle:
        for line in handle:
            if json.loads(line)['date_key'] is not None:
                expected['on_date'] += 1
    with (exchange / 'movie_release_selection.jsonl').open(encoding='utf-8') as handle:
        expected['selection'] = sum(1 for line in handle if json.loads(line)['release_event_id'])
    with driver.session(database=neo_database()) as session:
        session.run('CREATE CONSTRAINT wh_release_event IF NOT EXISTS '
                    'FOR (e:ReleaseEvent) REQUIRE (e.snapshot, e.release_event_id) IS UNIQUE').consume()
        session.run('CREATE CONSTRAINT wh_date IF NOT EXISTS '
                    'FOR (d:Date) REQUIRE (d.snapshot, d.date_key) IS UNIQUE').consume()
        state = session.run('''MATCH (w:WarehouseSnapshot {id:$snapshot})
                               RETURN w.token AS token, w.release_ready AS ready,
                                      w.release_token AS release_token''', snapshot=snapshot).single()
        if state is None or state['token'] != metadata['token']:
            raise ValueError('Neo4j 基础快照尚未发布或标识不一致，请先发布 8 张基础表')
        if state['ready'] and state['release_token'] == metadata['token']:
            return dict(status='already_published', **expected)
        for row in batches(events_file):
            session.run(NODE_EVENT, rows=row, snapshot=snapshot).consume()
        for row in batches(exchange / 'dim_date.jsonl'):
            session.run(NODE_DATE, rows=row, snapshot=snapshot).consume()
        session.run('CREATE INDEX wh_date_month IF NOT EXISTS FOR (d:Date) ON (d.snapshot, d.calendar_month)').consume()
        for row in batches(exchange / 'movie_release_selection.jsonl'):
            rows = [item for item in row if item['release_event_id']]
            if rows:
                session.run(LINK_SELECTION, rows=rows, snapshot=snapshot).consume()
        with events_file.open(encoding='utf-8') as handle:
            rows = (dict(release_event_id=item['release_event_id'], date_key=item['date_key'])
                    for item in map(json.loads, handle) if item['date_key'] is not None)
            while batch := list(islice(rows, 1000)):
                session.run(LINK_DATE, rows=batch, snapshot=snapshot).consume()
        actual = dict(
            events=session.run('MATCH (e:ReleaseEvent {snapshot:$snapshot}) RETURN count(e) AS n',
                               snapshot=snapshot).single(strict=True)['n'],
            dates=session.run('MATCH (d:Date {snapshot:$snapshot}) RETURN count(d) AS n',
                              snapshot=snapshot).single(strict=True)['n'],
            selection=session.run('''MATCH (:Movie {snapshot:$snapshot})-[r:SELECTED_RELEASE]->(:ReleaseEvent {snapshot:$snapshot})
                                     RETURN count(r) AS n''', snapshot=snapshot).single(strict=True)['n'],
            on_date=session.run('''MATCH (:ReleaseEvent {snapshot:$snapshot})-[r:ON_DATE]->(:Date {snapshot:$snapshot})
                                   RETURN count(r) AS n''', snapshot=snapshot).single(strict=True)['n'],
            has_release_event=session.run('''MATCH (:Movie {snapshot:$snapshot})-[r:HAS_RELEASE_EVENT]->(:ReleaseEvent {snapshot:$snapshot})
                                             RETURN count(r) AS n''', snapshot=snapshot).single(strict=True)['n'],
            orphan_events=session.run('''MATCH (e:ReleaseEvent {snapshot:$snapshot})
                                         WHERE NOT EXISTS {
                                             MATCH (:Movie {snapshot:$snapshot})-[:HAS_RELEASE_EVENT]->(e) }
                                         RETURN count(e) AS n''', snapshot=snapshot).single(strict=True)['n'],
            multi_movie_events=session.run('''MATCH (m:Movie {snapshot:$snapshot})-[:HAS_RELEASE_EVENT]->(e:ReleaseEvent {snapshot:$snapshot})
                                              WITH e, count(m) AS owners WHERE owners > 1 RETURN count(e) AS n''',
                                           snapshot=snapshot).single(strict=True)['n'])
        for key in ('events', 'dates', 'selection', 'on_date'):
            if actual[key] != expected[key]:
                raise ValueError(f'Neo4j {key}={actual[key]}，与交换清单 {expected[key]} 不一致')
        if actual['has_release_event'] != expected['events'] or actual['orphan_events'] or actual['multi_movie_events']:
            raise ValueError(f'Neo4j 上映事件血缘不完整：{actual}')
        session.run('''MATCH (w:WarehouseSnapshot {id:$snapshot, token:$token})
                       SET w.release_ready = true, w.release_token = $token,
                           w.release_rule_version = $rule_version, w.release_counts = $counts''',
                    snapshot=snapshot, token=metadata['token'],
                    rule_version=metadata['rule_version'],
                    counts=json.dumps(actual, sort_keys=True)).consume()
        return dict(status='published', expected=expected, actual=actual)


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description='导出发行时间三表并发布到 Spark 或 Neo4j')
    parser.add_argument('action', choices=('export', 'spark', 'neo4j'))
    parser.add_argument('snapshot')
    parser.add_argument('--database', default='etl')
    parser.add_argument('--exchange', default='data/warehouse-exchange')
    parser.add_argument('--spark-exchange-uri', help='集群可访问的交换目录根路径')
    parser.add_argument('--spark-root', default='data/warehouse-parquet')
    args = parser.parse_args()
    if args.action == 'export':
        print(json.dumps(export(args.database, args.snapshot, args.exchange), ensure_ascii=False, indent=2))
    else:
        exchange, metadata = read_exchange(args.exchange, args.snapshot)
        if args.action == 'spark':
            spark = spark_session()
            try:
                source = (f'{location(args.spark_exchange_uri)}/{args.snapshot}-release'
                          if args.spark_exchange_uri else exchange.resolve().as_uri())
                publish_spark(spark, source, args.spark_root, metadata)
            finally:
                spark.stop()
        else:
            with neo_driver() as driver:
                print(json.dumps(publish_graph(driver, exchange, metadata), ensure_ascii=False))
        print(f'{args.action} {args.snapshot} {metadata["token"]}')