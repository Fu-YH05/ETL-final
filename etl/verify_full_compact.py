"""Verify full compact load counts and restore deterministic source-record samples."""
import argparse
import hashlib
import json
from datetime import datetime,timezone
from pathlib import Path
from .local_db import dsn
from .scan_reviews_v2 import records, source_sha256

EXPECTED=dict(records=7_911_684,valid=7_911_595,quarantined=89,
              products=253_059,users=889_176,fallback=62_085)


def verify(input_path='data/raw/movies.txt.gz',sample_size=100,
           output_path='data/audit/compact_full_verification.json'):
    import psycopg
    source=Path(input_path).resolve()
    with psycopg.connect(dsn()) as conn:
        source_row=conn.execute('SELECT source_file_id,sha256 FROM source_file_version').fetchone()
        if not source_row:
            raise RuntimeError('source file is not registered')
        source_id,registered_hash=source_row
        actual=dict()
        actual['records']=conn.execute('SELECT count(*) FROM raw_review WHERE source_file_id=%s',(source_id,)).fetchone()[0]
        actual['valid']=conn.execute('SELECT count(*) FROM raw_review WHERE source_file_id=%s AND cardinality(validation_errors)=0',(source_id,)).fetchone()[0]
        actual['quarantined']=actual['records']-actual['valid']
        actual['products']=conn.execute('SELECT count(*) FROM product_edition').fetchone()[0]
        actual['manifest']=conn.execute('SELECT count(*) FROM crawl_manifest').fetchone()[0]
        actual['users']=conn.execute("SELECT count(DISTINCT reviewer_id) FROM raw_review WHERE reviewer_id IS NOT NULL AND reviewer_id<>''").fetchone()[0]
        actual['fallback']=conn.execute("SELECT count(*) FROM raw_review WHERE text_encoding='latin-1-fallback'").fetchone()[0]
        actual['checkpoint']=conn.execute('SELECT max(last_record) FROM load_checkpoint WHERE source_file_id=%s',(source_id,)).fetchone()[0]
        actual['database_size_bytes']=conn.execute('SELECT pg_database_size(current_database())').fetchone()[0]
        error_counts=dict(conn.execute('''SELECT error,count(*) FROM raw_review,
            LATERAL unnest(validation_errors) error GROUP BY error ORDER BY error''').fetchall())
        samples=conn.execute('''SELECT record_no,line_start,line_end,encode(raw_sha256,'hex')
            FROM raw_review WHERE source_file_id=%s ORDER BY md5(record_no::text || ':restore-v1') LIMIT %s''',
            (source_id,sample_size)).fetchall()
    file_hash=source_sha256(source)
    wanted={row[0]:row for row in samples}
    restored={}
    for number,line_start,line_end,lines in records(source):
        if number in wanted:
            restored[number]=(line_start,line_end,hashlib.sha256(b'\n'.join(lines)).hexdigest())
            if len(restored)==len(wanted):
                break
    restoration_failures=[]
    for number,expected_line_start,expected_line_end,expected_hash in samples:
        value=restored.get(number)
        if value!=(expected_line_start,expected_line_end,expected_hash):
            restoration_failures.append(dict(record_no=number,expected=[expected_line_start,expected_line_end,expected_hash],actual=value))
    checks={key:actual[key]==value for key,value in EXPECTED.items()}
    checks.update(manifest=actual['manifest']==EXPECTED['products'],checkpoint=actual['checkpoint']==EXPECTED['records'],
                  source_hash=file_hash==registered_hash,source_restore=not restoration_failures)
    report=dict(status='passed' if all(checks.values()) else 'failed',verified_at=datetime.now(timezone.utc).isoformat(),
                expected=EXPECTED,actual=actual,error_counts=error_counts,checks=checks,
                source_sha256=file_hash,restored_samples=len(restored),restoration_failures=restoration_failures)
    output=Path(output_path)
    output.parent.mkdir(parents=True,exist_ok=True)
    output.write_text(json.dumps(report,ensure_ascii=False,indent=2),encoding='utf-8')
    print(json.dumps(report,ensure_ascii=False))
    if report['status']!='passed':
        raise AssertionError(checks)


if __name__=='__main__':
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--input',default='data/raw/movies.txt.gz')
    parser.add_argument('--sample-size',type=int,default=100)
    parser.add_argument('--output',default='data/audit/compact_full_verification.json')
    args=parser.parse_args()
    verify(args.input,args.sample_size,args.output)
