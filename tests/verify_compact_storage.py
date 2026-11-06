"""Create and exercise the isolated compact acceptance database."""
import json
from pathlib import Path
import psycopg
from psycopg import sql
from etl.local_db import dsn
from etl.load_compact_reviews import load


def verify():
    name='etl_compact_acceptance'
    with psycopg.connect(dsn('postgres'),autocommit=True) as conn:
        if not conn.execute('SELECT 1 FROM pg_database WHERE datname=%s',(name,)).fetchone():
            conn.execute(sql.SQL('CREATE DATABASE {}').format(sql.Identifier(name)))
    connection=dsn(name)
    with psycopg.connect(connection,autocommit=True) as conn:
        if conn.execute("SELECT to_regclass('public.schema_version')").fetchone()[0] is None:
            conn.execute(Path('sql/compact_schema.sql').read_text(encoding='utf-8'))
        conn.execute('TRUNCATE crawl_manifest,product_edition,raw_review,load_checkpoint,source_file_version,etl_run CASCADE')
    fixture=Path('tests/fixtures/reviews.txt.gz')
    load(fixture,connection,batch_size=4,max_batches=1)
    load(fixture,connection,batch_size=4)
    load(fixture,connection,batch_size=4)
    with psycopg.connect(connection) as conn:
        counts=conn.execute('''SELECT (SELECT count(*) FROM raw_review),
            (SELECT count(*) FROM product_edition),(SELECT count(*) FROM crawl_manifest),
            (SELECT max(last_record) FROM load_checkpoint)''').fetchone()
        if counts!=(12,11,11,12):
            raise AssertionError(counts)
        source_id=conn.execute('SELECT source_file_id FROM source_file_version').fetchone()[0]
        restored=conn.execute('SELECT count(*) FROM source_review WHERE source_file_id=%s',(source_id,)).fetchone()[0]
        if restored!=12:
            raise AssertionError(restored)
        size=conn.execute('SELECT pg_database_size(current_database())').fetchone()[0]
    result=dict(status='passed',reviews=12,products=11,idempotence='passed',resume='passed',database_size_bytes=size)
    Path('data/audit/compact_acceptance.json').write_text(json.dumps(result,indent=2),encoding='utf-8')
    print(json.dumps(result))


if __name__=='__main__':
    verify()
