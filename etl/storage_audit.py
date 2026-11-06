"""Measure PostgreSQL storage before designing a compact migration."""
import json
from pathlib import Path
from .local_db import dsn


def audit():
    import psycopg
    with psycopg.connect(dsn(), connect_timeout=10) as connection:
        relations = connection.execute('''
            SELECT c.relname, pg_relation_size(c.oid), pg_indexes_size(c.oid),
                   pg_total_relation_size(c.oid), coalesce(s.n_live_tup,0)::bigint,
                   coalesce(s.n_dead_tup,0)::bigint
            FROM pg_class c JOIN pg_namespace n ON n.oid=c.relnamespace
            LEFT JOIN pg_stat_user_tables s ON s.relid=c.oid
            WHERE n.nspname='public' AND c.relkind IN ('r','m')
            ORDER BY pg_total_relation_size(c.oid) DESC
        ''').fetchall()
        database_size = connection.execute('SELECT pg_database_size(current_database())').fetchone()[0]
        checkpoint = connection.execute('SELECT max(last_record) FROM batch_checkpoint').fetchone()[0]
    report = dict(database_size_bytes=database_size, committed_review_checkpoint=checkpoint,
        relations=[dict(name=row[0],heap_bytes=row[1],index_bytes=row[2],total_bytes=row[3],
                        live_rows=row[4],dead_rows=row[5]) for row in relations])
    output = Path('data/audit/storage_audit.json')
    output.parent.mkdir(parents=True,exist_ok=True)
    output.write_text(json.dumps(report,indent=2),encoding='utf-8')
    print(json.dumps(report))


if __name__=='__main__':
    audit()
