import json
import os
from pathlib import Path

from psycopg import connect
from psycopg.rows import dict_row

from etl.local_db import dsn
from .snapshot import TABLES, attach, manifest


def location(path):
    return path.rstrip('/') if '://' in path else Path(path).resolve().as_uri().rstrip('/')


def spark_session(master=None):
    from pyspark.sql import SparkSession

    builder = (SparkSession.builder.appName('Amazon Movie Warehouse')
               .config('spark.sql.session.timeZone', 'UTC'))
    if host := os.getenv('WAREHOUSE_SPARK_DRIVER_HOST'):
        builder = builder.config('spark.driver.host', host).config('spark.driver.bindAddress', '0.0.0.0')
    if master:
        builder = builder.master(master)
    elif value := os.getenv('WAREHOUSE_SPARK_MASTER'):
        builder = builder.master(value)
    return builder.getOrCreate()


def neo_driver():
    from neo4j import GraphDatabase

    return GraphDatabase.driver(os.getenv('WAREHOUSE_NEO4J_URI', 'bolt://127.0.0.1:7687'),
                                auth=(os.getenv('WAREHOUSE_NEO4J_USER', 'neo4j'),
                                      os.environ['WAREHOUSE_NEO4J_PASSWORD']), connection_timeout=5)


def neo_database():
    return os.getenv('WAREHOUSE_NEO4J_DATABASE', 'neo4j')


class Postgres:
    def __init__(self, database, snapshot):
        self.conn = connect(dsn(database), connect_timeout=5, autocommit=True)
        try:
            attach(self.conn, snapshot)
            self.conn.execute('SET default_transaction_read_only TO on')
            self.conn.execute("SET statement_timeout TO '120s'")
            self.metadata = manifest(self.conn)
        except BaseException:
            self.conn.close()
            raise

    def fetch(self, statement, params):
        with self.conn.cursor(row_factory=dict_row) as cursor:
            cursor.execute(statement, params)
            return cursor.fetchall()

    def table_counts(self):
        return {table: self.conn.execute(f'SELECT count(*) FROM {table}').fetchone()[0] for table in TABLES}

    def close(self):
        self.conn.close()


RELEASE_TABLES = ('dim_date', 'movie_release_event', 'movie_release_selection')


class Spark:
    def __init__(self, session, root, snapshot):
        self.session = session.newSession()
        base = f'{location(root)}/{snapshot}'
        (row,) = self.session.read.parquet(f'{base}/_manifest').collect()
        self.metadata = row.asDict()
        if isinstance(self.metadata.get('counts'), str):
            self.metadata['counts'] = json.loads(self.metadata['counts'])
        for table in TABLES:
            self.session.read.parquet(f'{base}/{table}').createOrReplaceTempView(table)
        # 上映时间三张表按需加载：仅 bulk_release_v3 之后的快照带 release 目录。
        try:
            release = self.session.read.parquet(f'{base}/release/_manifest').collect()
        except Exception:
            self.release = None
        else:
            manifest = release[0].asDict()
            counts = manifest['counts']
            if isinstance(counts, str):
                counts = json.loads(counts)
            if manifest['snapshot'] != snapshot:
                raise ValueError('Spark 上映扩展的快照名与基础快照不一致')
            if manifest['token'] != self.metadata['token']:
                raise ValueError('Spark 上映扩展的 token 与基础快照不一致')
            for table in RELEASE_TABLES:
                data = self.session.read.parquet(f'{base}/release/{table}')
                actual = data.count()
                if actual != counts[table]:
                    raise ValueError(f'Spark 上映扩展 {table}={actual}，与扩展清单 {counts[table]} 不一致')
                data.createOrReplaceTempView(table)
            self.release = counts

    def fetch(self, statement, params):
        return [row.asDict() for row in self.session.sql(statement, args=params).collect()]

    def table_counts(self):
        return {table: self.session.sql(f'SELECT count(*) AS n FROM {table}').collect()[0]['n']
                for table in TABLES}


class Neo4j:
    def __init__(self, driver, snapshot):
        from neo4j import Query, READ_ACCESS

        self.query = Query
        self.session = driver.session(database=neo_database(), default_access_mode=READ_ACCESS)
        self.snapshot = snapshot
        try:
            records = self.fetch('''MATCH (w:WarehouseSnapshot {id:$snapshot, ready:true})
                                     RETURN w.token AS token, w.version AS version, w.counts AS counts,
                                            coalesce(w.release_ready, false) AS release_ready''', {})
            if len(records) != 1:
                raise ValueError('Neo4j 快照尚未发布')
            self.metadata = records[0]
            self.release = bool(self.metadata.pop('release_ready'))
            if isinstance(self.metadata.get('counts'), str):
                self.metadata['counts'] = json.loads(self.metadata['counts'])
        except BaseException:
            self.session.close()
            raise

    def fetch(self, statement, params):
        return self.session.run(self.query(statement, timeout=120), {**params, 'snapshot': self.snapshot}).data()

    def table_counts(self):
        queries = {
            'movie': 'MATCH (n:Movie {snapshot:$snapshot}) RETURN count(n) AS n',
            'edition': 'MATCH (n:Edition {snapshot:$snapshot}) RETURN count(n) AS n',
            'review': 'MATCH (n:Review {snapshot:$snapshot}) RETURN count(n) AS n',
            'classification': 'MATCH (n:Classification {snapshot:$snapshot}) RETURN count(n) AS n',
            'credit': 'MATCH (:Person {snapshot:$snapshot})-[r:CREDIT]->(:Movie) RETURN count(r) AS n',
            'genre': 'MATCH (:Movie {snapshot:$snapshot})-[r:IN_GENRE]->(:Genre) RETURN count(r) AS n',
            'page': 'MATCH (:Edition {snapshot:$snapshot})-[r:HAS_PAGE]->(:Page) RETURN count(r) AS n',
            'movie_stats': 'MATCH (n:Movie {snapshot:$snapshot}) WHERE n.review_count IS NOT NULL RETURN count(n) AS n',
        }
        return {table: self.session.run(query, snapshot=self.snapshot).single(strict=True)['n']
                for table, query in queries.items()}

    def close(self):
        self.session.close()
