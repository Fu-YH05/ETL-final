"""COPY parser batches to PostgreSQL with atomic source/data/checkpoint writes."""
import argparse
import gzip
import json
import os
import shutil
from pathlib import Path
from uuid import uuid4
from .parse_reviews import sha256


def load(directory, dsn, max_batches=None, fail_batch=None):
    import psycopg
    from psycopg.types.json import Jsonb
    root = Path(directory).resolve()
    source = json.loads((root / 'source.json').read_text(encoding='utf-8'))
    run_id = uuid4()
    with psycopg.connect(dsn, autocommit=True) as conn:
        conn.execute('SELECT pg_advisory_lock(%s)',(int(source['sha256'][:15],16),))
        conn.execute("INSERT INTO etl_run(run_id,job_name,rule_version,status) VALUES (%s,'load_reviews',%s,'running')",
                     (run_id,source['parser_version']))
        try:
            conn.execute('''INSERT INTO source_file_version
                (sha256,source_url,local_path,size_bytes,downloaded_at,observed_at,parser_version)
                VALUES (%s,%s,%s,%s,%s,%s,%s) ON CONFLICT(sha256) DO NOTHING''',
                (source['sha256'],source['source_url'],source['input_path'],source['size_bytes'],
                 source['downloaded_at'],source['observed_at'],source['parser_version']))
            completed, loaded = 0, 0
            conn.execute('CREATE TEMP TABLE incoming (p jsonb NOT NULL)')
            for number,batch in enumerate(sorted(root.glob('batch-[0-9]*')),1):
                meta=json.loads((batch/'meta.json').read_text(encoding='utf-8'))
                if batch.name != f'batch-{number:08d}' or meta['first_record'] != completed+1:
                    raise ValueError('Non-contiguous batches')
                for name,digest in meta['files'].items():
                    if sha256(batch/name) != digest:
                        raise ValueError(f'Corrupt batch: {batch/name}')
                completed=meta['last_record']
                digest=sha256(batch/'meta.json')
                old=conn.execute('''SELECT batch_hash FROM batch_checkpoint
                    WHERE file_sha256=%s AND parser_version=%s AND batch_no=%s''',
                    (source['sha256'],source['parser_version'],number)).fetchone()
                if old:
                    if old[0] != digest:
                        raise ValueError('Checkpoint differs; versioned rebuild required')
                    continue
                if shutil.disk_usage(root).free < 8*1024**3:
                    raise OSError('Less than 8 GiB free; stop database load safely')
                with conn.transaction():
                    conn.execute('TRUNCATE incoming')
                    with conn.cursor().copy('COPY incoming(p) FROM STDIN') as copy:
                        for name in meta['files']:
                            opener=gzip.open if name.endswith('.gz') else open
                            with opener(batch/name,'rt',encoding='utf-8') as stream:
                                for line in stream:
                                    copy.write_row((Jsonb(json.loads(line)),))
                    counts=conn.execute("SELECT count(*),count(DISTINCT (p->>'record_no')::bigint),min((p->>'record_no')::bigint),max((p->>'record_no')::bigint) FROM incoming").fetchone()
                    expected=meta['last_record']-meta['first_record']+1
                    if counts != (expected,expected,meta['first_record'],meta['last_record']):
                        raise ValueError('Batch count/record bounds differ')
                    bad=conn.execute("SELECT count(*) FROM incoming WHERE p->>'source_review_id' <> 'src:' || %s || ':' || (p->>'record_no')",(source['sha256'],)).fetchone()[0]
                    if bad:
                        raise ValueError('Source review IDs differ from manifest')
                    conn.execute('''INSERT INTO source_record
                        (source_record_id,source_type,file_sha256,locator,raw_sha256,run_id)
                        SELECT p->>'source_review_id','review',%s,
                        jsonb_build_object('record_no',p->'record_no','line_start',p->'line_start','line_end',p->'line_end'),
                        p->>'raw_sha256',%s FROM incoming ON CONFLICT DO NOTHING''',(source['sha256'],run_id))
                    conn.execute('''INSERT INTO raw_review
                        (source_review_id,file_sha256,record_no,line_start,line_end,raw_bytes,fields,normalized,parse_status,errors)
                        SELECT p->>'source_review_id',%s,(p->>'record_no')::bigint,(p->>'line_start')::bigint,
                        (p->>'line_end')::bigint,decode(p->>'raw_base64','base64'),p->'fields',p->'normalized',p->>'status',p->'errors'
                        FROM incoming ON CONFLICT DO NOTHING''',(source['sha256'],))
                    conn.execute('''INSERT INTO quarantine_record(source_review_id,reasons)
                        SELECT p->>'source_review_id',p->'errors' FROM incoming
                        WHERE p->>'status'='quarantined' ON CONFLICT DO NOTHING''')
                    conn.execute('''INSERT INTO product_edition(product_id)
                        SELECT DISTINCT p->'normalized'->>'asin' FROM incoming
                        WHERE p->'normalized'->>'asin' ~ '^[A-Z0-9]{10}$' ON CONFLICT DO NOTHING''')
                    conn.execute('''INSERT INTO crawl_manifest(asin,original_url)
                        SELECT DISTINCT p->'normalized'->>'asin','https://www.amazon.com/dp/' || (p->'normalized'->>'asin')
                        FROM incoming WHERE p->'normalized'->>'asin' ~ '^[A-Z0-9]{10}$' ON CONFLICT DO NOTHING''')
                    if fail_batch == number:
                        raise RuntimeError('Injected interruption before checkpoint')
                    conn.execute('''INSERT INTO batch_checkpoint
                        (file_sha256,parser_version,batch_no,last_record,batch_hash,run_id)
                        VALUES (%s,%s,%s,%s,%s,%s)''',
                        (source['sha256'],source['parser_version'],number,completed,digest,run_id))
                loaded+=1
                print(json.dumps(dict(batch=number,last_record=completed)),flush=True)
                if max_batches and loaded>=max_batches:
                    conn.execute("UPDATE etl_run SET status='interrupted',finished_at=now() WHERE run_id=%s",(run_id,))
                    return
            conn.execute("UPDATE etl_run SET status='success',finished_at=now() WHERE run_id=%s",(run_id,))
        except BaseException:
            if not conn.closed:
                try:
                    conn.execute("UPDATE etl_run SET status='failed',finished_at=now() WHERE run_id=%s",(run_id,))
                except Exception:
                    pass  # Preserve the original load failure when logging also fails.
            raise


if __name__ == '__main__':
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--input',required=True)
    parser.add_argument('--max-batches',type=int)
    args=parser.parse_args()
    load(args.input,os.environ['ETL_DATABASE_URL'],args.max_batches)
