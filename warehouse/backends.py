import os
from pathlib import Path

from psycopg import connect
from psycopg.rows import dict_row

from etl.local_db import dsn
from .snapshot import attach, manifest


def location(path):
    return path.rstrip('/') if '://' in path else Path(path).resolve().as_uri().rstrip('/')


def spark_session():
    from pyspark.sql import SparkSession

    builder = (SparkSession.builder.appName('Amazon Movie Warehouse')
               .config('spark.sql.session.timeZone', 'UTC'))
    if master := os.getenv('WAREHOUSE_SPARK_MASTER'):
        builder = builder.master(master)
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

    def close(self):
        self.conn.close()


class Spark:
    def __init__(self, session, root, snapshot):
        from .snapshot import TABLES

        self.session = session.newSession()
        base = f'{location(root)}/{snapshot}'
        (row,) = self.session.read.parquet(f'{base}/_manifest').collect()
        self.metadata = row.asDict()
        for table in TABLES:
            self.session.read.parquet(f'{base}/{table}').createOrReplaceTempView(table)

    def fetch(self, statement, params):
        return [row.asDict() for row in self.session.sql(statement, args=params).collect()]


class Neo4j:
    def __init__(self, driver, snapshot):
        from neo4j import Query, READ_ACCESS

        self.query = Query
        self.session = driver.session(database=neo_database(), default_access_mode=READ_ACCESS)
        self.snapshot = snapshot
        try:
            records = self.fetch('''MATCH (w:WarehouseSnapshot {id:$snapshot, ready:true})
                                     RETURN w.token AS token, w.version AS version''', {})
            if len(records) != 1:
                raise ValueError('Neo4j 快照尚未发布')
            self.metadata = records[0]
        except BaseException:
            self.session.close()
            raise

    def fetch(self, statement, params):
        return self.session.run(self.query(statement, timeout=120), {**params, 'snapshot': self.snapshot}).data()

    def close(self):
        self.session.close()
