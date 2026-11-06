"""Real PostgreSQL rollback, recovery, FK and idempotent load acceptance."""
import json
from pathlib import Path
from etl.local_db import dsn
from etl.load_reviews import load
from etl.parse_reviews import run
import psycopg

ROOT=Path(__file__).resolve().parents[1]


def verify():
    output=ROOT/'data/db-acceptance'
    run(ROOT/'tests/fixtures/reviews.txt.gz',output,4,compress=True)
    connection=dsn('etl_acceptance')
    def counts():
        with psycopg.connect(connection) as conn:
            return conn.execute('SELECT (SELECT count(*) FROM raw_review),(SELECT count(*) FROM source_record),(SELECT count(*) FROM batch_checkpoint),(SELECT count(*) FROM crawl_manifest)').fetchone()
    before=counts()
    if before != (0,0,0,0):
        raise ValueError('Acceptance database must be empty; do not reset production data')
    try:
        load(output,connection,fail_batch=1)
    except RuntimeError as exc:
        assert 'Injected interruption' in str(exc)
    else:
        raise AssertionError('Failure injection did not fire')
    assert counts() == before, 'Data and checkpoint must roll back together'
    load(output,connection,max_batches=1)
    assert counts() == (4,4,1,3)
    load(output,connection)
    final=counts()
    assert final == (12,12,3,11), final
    load(output,connection)
    assert counts() == final
    with psycopg.connect(connection) as conn:
        measured=conn.execute("SELECT count(*) FILTER(WHERE parse_status='valid'),count(*) FILTER(WHERE parse_status='quarantined'),count(DISTINCT nullif(fields->>'review/userId','')) FROM raw_review").fetchone()
        assert measured == (9,3,6), measured
        report=dict(status='passed',postgres_version=conn.execute('SHOW server_version').fetchone()[0],
                    raw_reviews=12,valid=9,quarantined=3,products=11,users=6,
                    rollback='passed',resume='passed',idempotence='passed')
    (ROOT/'data/database-verification.json').write_text(json.dumps(report,indent=2),encoding='utf-8')
    print(json.dumps(report))


if __name__=='__main__':
    verify()
