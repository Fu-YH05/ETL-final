import argparse
from itertools import islice
import json
from uuid import uuid4

from .backends import location, neo_database, neo_driver, spark_session
from .snapshot import TABLES, read_exchange

NODES = {
    'movie': ('Movie', 'movie_id'), 'edition': ('Edition', 'product_id'),
    'review': ('Review', 'review_id'), 'classification': ('Classification', 'classification'),
    'credit': ('Person', 'person_id'), 'genre': ('Genre', 'genre'), 'page': ('Page', 'page_url'),
}
IMPORTS = {
    'edition': '''WITH n, row OPTIONAL MATCH (m:Movie {snapshot:$snapshot, movie_id:row.movie_id})
                  FOREACH (_ IN CASE WHEN m IS NULL THEN [] ELSE [1] END | MERGE (n)-[:EDITION_OF]->(m))''',
    'credit': '''WITH n, row MATCH (m:Movie {snapshot:$snapshot, movie_id:row.movie_id})
                  MERGE (n)-[:CREDIT {role:row.role}]->(m)''',
    'genre': '''WITH n, row MATCH (m:Movie {snapshot:$snapshot, movie_id:row.movie_id})
                 MERGE (m)-[:IN_GENRE]->(n)''',
    'page': '''WITH n, row MATCH (e:Edition {snapshot:$snapshot, product_id:row.product_id})
                MERGE (e)-[:HAS_PAGE]->(n)''',
    'review': '''WITH n, row MATCH (m:Movie {snapshot:$snapshot, movie_id:row.movie_id}),
                   (e:Edition {snapshot:$snapshot, product_id:row.product_id})
                 MERGE (n)-[:REVIEWS]->(m) MERGE (n)-[:ON_EDITION]->(e)''',
    'movie_stats': '''UNWIND $rows AS row MATCH (m:Movie {snapshot:$snapshot, movie_id:row.movie_id})
                      SET m += row''',
}
VERIFICATION = {
    'credit': '(:Person {snapshot:$snapshot})-[r:CREDIT]->(:Movie)',
    'genre': '(:Movie {snapshot:$snapshot})-[r:IN_GENRE]->(:Genre)',
    'page': '(:Edition {snapshot:$snapshot})-[r:HAS_PAGE]->(:Page)',
    'movie_stats': '(r:Movie {snapshot:$snapshot}) WHERE r.review_count IS NOT NULL',
    'review_movie': '(:Review {snapshot:$snapshot})-[r:REVIEWS]->(:Movie)',
    'review_edition': '(:Review {snapshot:$snapshot})-[r:ON_EDITION]->(:Edition)',
}


def graph_import(table):
    if table == 'movie_stats':
        return IMPORTS[table]
    label, key = NODES[table]
    properties = {'credit': 'SET n.person_name = row.person_name', 'genre': '', 'page': ''}
    return (f'UNWIND $rows AS row MERGE (n:{label} {{snapshot:$snapshot, {key}:row.{key}}}) '
            + properties.get(table, 'SET n += row') + '\n' + IMPORTS.get(table, ''))


def publish_graph(driver, exchange, metadata):
    snapshot = metadata['snapshot']
    with driver.session(database=neo_database()) as session:
        session.run('CREATE CONSTRAINT wh_snapshot IF NOT EXISTS FOR (w:WarehouseSnapshot) REQUIRE w.id IS UNIQUE').consume()
        for label, key in NODES.values():
            session.run(f'CREATE CONSTRAINT wh_{label.lower()} IF NOT EXISTS FOR (n:{label}) '
                        f'REQUIRE (n.snapshot, n.{key}) IS UNIQUE').consume()
        session.run('CREATE INDEX wh_person_name IF NOT EXISTS FOR (p:Person) ON (p.snapshot, p.person_name)').consume()
        state = session.run('''MERGE (w:WarehouseSnapshot {id:$snapshot})
                               ON CREATE SET w.token=$token, w.version=$version, w.counts=$counts, w.ready=false
                               RETURN w.token AS token, w.version AS version, w.counts AS counts, w.ready AS ready''',
                            snapshot=snapshot, token=metadata['token'], version=metadata['version'],
                            counts=json.dumps(metadata['counts'], sort_keys=True)).single(strict=True)
        existing_counts = json.loads(state['counts']) if state['counts'] else None
        if (state['token'] != metadata['token'] or state['version'] != metadata['version']
                or existing_counts != metadata['counts']):
            raise ValueError('Neo4j 已有同名异源快照，已发布快照不可变，请使用新快照名')
        if state['ready']:
            return
        patterns = {table: f'(r:{label} {{snapshot:$snapshot}})' for table, (label, _) in NODES.items()}
        patterns.update(VERIFICATION)
        counts = dict(metadata['counts'])
        for table in TABLES:
            with (exchange / f'{table}.jsonl').open(encoding='utf-8') as handle:
                rows = map(json.loads, handle)
                while batch := list(islice(rows, 1000)):
                    session.run(graph_import(table), rows=batch, snapshot=snapshot).consume()
        for item, pattern in patterns.items():
            expected = counts['review'] if item.startswith('review_') else counts[item]
            actual = session.run(f'MATCH {pattern} RETURN count(r) AS n', snapshot=snapshot).single(strict=True)['n']
            if actual != expected:
                raise ValueError(f'Neo4j {item} expected {expected} got {actual}')
        session.run('MATCH (w:WarehouseSnapshot {id:$snapshot, token:$token}) SET w.ready=true',
                    snapshot=snapshot, token=metadata['token']).consume()


def spark_schema(fields):
    types = {'i': 'INT', 'l': 'BIGINT', '': 'STRING'}
    return ', '.join(f'{name} {types[kind]}' for name, _, kind in (field.partition(':') for field in fields.split()))


def publish_spark(spark, source, root, metadata):
    from pyspark.sql import functions as F

    snapshot = metadata['snapshot']
    target = f'{location(root)}/{snapshot}'
    staging = f'{target}.pending-{uuid4().hex}'
    jvm = spark.sparkContext._jvm
    path = jvm.org.apache.hadoop.fs.Path
    fs = path(target).getFileSystem(spark.sparkContext._jsc.hadoopConfiguration())
    if fs.exists(path(target)):
        (existing,) = spark.read.parquet(f'{target}/_manifest').collect()
        existing_counts = json.loads(existing.counts) if existing.counts else None
        if (existing.token != metadata['token'] or existing.version != metadata['version']
                or existing_counts != metadata['counts']):
            raise ValueError('Spark 已有同名异源快照，已发布快照不可变，请使用新快照名')
        return
    try:
        for table, fields in TABLES.items():
            data = (spark.read.schema(spark_schema(fields)).option('mode', 'FAILFAST')
                    .json(f'{source}/{table}.jsonl'))
            if table not in ('edition', 'review'):
                data = data.coalesce(1)
            data.write.parquet(f'{staging}/{table}', compression='snappy')
            if spark.read.parquet(f'{staging}/{table}').count() != metadata['counts'][table]:
                raise ValueError(f'Spark {table} differs from manifest')
        spark.range(1).select(
            F.lit(metadata['snapshot']).alias('snapshot'), F.lit(metadata['token']).alias('token'),
            F.lit(metadata['version']).alias('version'),
            F.lit(json.dumps(metadata['counts'], sort_keys=True)).alias('counts')).write.parquet(f'{staging}/_manifest')
        # FileContext rename without OVERWRITE fails atomically if another writer published first.
        context = jvm.org.apache.hadoop.fs.FileContext.getFileContext(path(target).toUri(),
                                                                     spark.sparkContext._jsc.hadoopConfiguration())
        gateway = spark.sparkContext._gateway
        options = gateway.new_array(jvm.org.apache.hadoop.fs.Options.Rename, 1)
        options[0] = jvm.org.apache.hadoop.fs.Options.Rename.NONE
        context.rename(path(staging), path(target), options)
    finally:
        if fs.exists(path(staging)):
            fs.delete(path(staging), True)


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description='将同一分析快照发布到 Spark 或 Neo4j')
    parser.add_argument('engine', choices=('spark', 'neo4j'))
    parser.add_argument('snapshot')
    parser.add_argument('--exchange', default='data/warehouse-exchange')
    parser.add_argument('--spark-exchange-uri', help='由集群可访问的目录，须是 exchange 根目录的完整副本')
    parser.add_argument('--spark-root', default='data/warehouse-parquet')
    args = parser.parse_args()
    exchange, metadata = read_exchange(args.exchange, args.snapshot)
    if args.engine == 'spark':
        spark = spark_session()
        try:
            source = f'{location(args.spark_exchange_uri)}/{args.snapshot}' if args.spark_exchange_uri else exchange.as_uri()
            publish_spark(spark, source, args.spark_root, metadata)
        finally:
            spark.stop()
    else:
        with neo_driver() as driver:
            publish_graph(driver, exchange, metadata)
    print(f'{args.engine} {args.snapshot} {metadata["token"]}')
