"""Capture sufficient metadata to prove and rebuild the legacy derived database."""
import json
from pathlib import Path
from datetime import datetime,timezone
from .local_db import dsn


def snapshot():
    import psycopg
    tables=('raw_review','source_record','quarantine_record','product_edition','crawl_manifest',
            'batch_checkpoint','external_title','external_credit','external_person','external_title_alias')
    with psycopg.connect(dsn(),connect_timeout=10) as conn:
        counts={table:conn.execute(f'SELECT count(*) FROM {table}').fetchone()[0] for table in tables}
        source_files=[dict(zip(('sha256','source_url','local_path','size_bytes','downloaded_at','parser_version'),row))
            for row in conn.execute('SELECT sha256,source_url,local_path,size_bytes,downloaded_at,parser_version FROM source_file_version')]
        runs=[dict(zip(('run_id','job_name','rule_version','started_at','finished_at','status','counters'),row))
            for row in conn.execute('SELECT run_id::text,job_name,rule_version,started_at,finished_at,status,counters FROM etl_run ORDER BY started_at')]
        checkpoints=[dict(zip(('file_sha256','parser_version','batch_no','last_record','batch_hash','committed_at'),row))
            for row in conn.execute('SELECT file_sha256,parser_version,batch_no,last_record,batch_hash,committed_at FROM batch_checkpoint ORDER BY batch_no')]
        database_size=conn.execute('SELECT pg_database_size(current_database())').fetchone()[0]
    report=dict(captured_at=datetime.now(timezone.utc).isoformat(),database='etl',database_size_bytes=database_size,
                counts=counts,source_files=source_files,runs=runs,checkpoints=checkpoints,
                recovery_inputs=['data/raw/movies.txt.gz','data/parsed/amazon-v1','data/external','sql/schema.sql'],
                note='Legacy database contains derived copies. Rebuild from immutable source and versioned parsers.')
    output=Path('data/audit/legacy_database_snapshot.json')
    output.write_text(json.dumps(report,ensure_ascii=False,indent=2,default=str),encoding='utf-8')
    print(json.dumps({'database_size_bytes':database_size,'counts':counts,'checkpoints':len(checkpoints)}))


if __name__=='__main__':
    snapshot()
