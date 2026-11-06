"""Stream v2 records directly into the compact PostgreSQL schema."""
import hashlib
import json
import argparse
from pathlib import Path
from uuid import uuid4
from datetime import datetime, timezone
from decimal import Decimal, InvalidOperation
import re
from .scan_reviews_v2 import records, fields_from_lines, validate, decode_value, VERSION, source_sha256


def normalized_row(number,line_start,line_end,lines):
    fields,errors=fields_from_lines(lines)
    asin=validate(fields,errors)
    decoded={}
    fallback=False
    for key,value in fields.items():
        decoded[key],encoding=decode_value(value)
        fallback |= encoding!='utf-8'
    helpful=re.fullmatch(rb'(\d+)/(\d+)',fields.get(b'review/helpfulness',b''))
    if helpful and int(helpful[1])<=int(helpful[2]):
        helpful_votes,total_votes=map(int,helpful.groups())
    else:
        helpful_votes=total_votes=None
    try:
        score=Decimal(fields.get(b'review/score',b'').decode('ascii'))
        if not score.is_finite() or not 1<=score<=5:
            score=None
    except (UnicodeDecodeError,InvalidOperation):
        score=None
    try:
        review_time=int(fields.get(b'review/time',b''))
        review_time_utc=datetime.fromtimestamp(review_time,timezone.utc)
    except (ValueError,OverflowError,OSError):
        review_time=review_time_utc=None
    return (number,line_start,line_end,asin.decode('ascii') if re.fullmatch(rb'[A-Z0-9]{10}',asin) else None,
        decoded.get(b'review/userId') or None,decoded.get(b'review/profileName'),helpful_votes,total_votes,
        score,review_time,review_time_utc,decoded.get(b'review/summary'),decoded.get(b'review/text'),
        'latin-1-fallback' if fallback else 'utf-8',sorted(set(errors)),hashlib.sha256(b'\n'.join(lines)).digest())


def load(input_path,dsn,batch_size=10000,max_batches=None):
    import psycopg
    from psycopg.types.array import ListDumper
    source=Path(input_path).resolve()
    file_hash=source_sha256(source)
    evidence_path=Path(str(source)+'.download.json')
    evidence=json.loads(evidence_path.read_text(encoding='utf-8')) if evidence_path.exists() else {}
    run_id=uuid4()
    with psycopg.connect(dsn,autocommit=True) as conn:
        conn.execute('SELECT pg_advisory_lock(%s)',(int(file_hash[:15],16),))
        conn.execute("INSERT INTO etl_run(run_id,job_name,rule_version,status) VALUES (%s,'load_compact_reviews',%s,'running')",(run_id,VERSION))
        source_id=conn.execute('''INSERT INTO source_file_version
            (source_name,source_url,local_path,sha256,size_bytes,downloaded_at,parser_version)
            VALUES ('amazon_movies_reviews',%s,%s,%s,%s,%s,%s)
            ON CONFLICT(sha256) DO UPDATE SET parser_version=excluded.parser_version
            RETURNING source_file_id''',(evidence.get('url'),str(source),file_hash,source.stat().st_size,
                evidence.get('downloaded_at'),VERSION)).fetchone()[0]
        checkpoint=conn.execute('SELECT last_record FROM load_checkpoint WHERE source_file_id=%s AND parser_version=%s',(source_id,VERSION)).fetchone()
        completed=checkpoint[0] if checkpoint else 0
        conn.execute('''CREATE TEMP TABLE incoming_review (
            record_no integer,line_start integer,line_end integer,asin char(10),reviewer_id text,
            profile_name text,helpful_votes integer,total_votes integer,score numeric(2,1),
            review_time_unix bigint,review_time_utc timestamptz,summary text,review_text text,
            text_encoding text,validation_errors text[],raw_sha256 bytea)''')
        pending=[]
        batches=0
        try:
            for item in records(source):
                if item[0]<=completed:
                    continue
                pending.append(normalized_row(*item))
                if len(pending)>=batch_size:
                    commit(conn,source_id,run_id,pending)
                    completed=pending[-1][0]
                    pending=[]
                    batches+=1
                    print(json.dumps({'batch':batches,'last_record':completed}),flush=True)
                    if max_batches and batches>=max_batches:
                        conn.execute("UPDATE etl_run SET status='interrupted',finished_at=now() WHERE run_id=%s",(run_id,))
                        return
            if pending:
                commit(conn,source_id,run_id,pending)
                completed=pending[-1][0]
            conn.execute("UPDATE etl_run SET status='success',finished_at=now(),counters=%s WHERE run_id=%s",
                (json.dumps({'last_record':completed}),run_id))
        except BaseException:
            if not conn.closed:
                try:
                    conn.execute("UPDATE etl_run SET status='failed',finished_at=now() WHERE run_id=%s",(run_id,))
                except Exception:
                    pass
            raise


def commit(conn,source_id,run_id,rows):
    with conn.transaction():
        conn.execute('TRUNCATE incoming_review')
        with conn.cursor().copy('COPY incoming_review FROM STDIN') as copy:
            for row in rows:
                copy.write_row(row)
        conn.execute('''INSERT INTO raw_review
            (source_file_id,record_no,line_start,line_end,asin,reviewer_id,profile_name,
             helpful_votes,total_votes,score,review_time_unix,review_time_utc,summary,review_text,
             text_encoding,validation_errors,raw_sha256)
            SELECT %s,record_no,line_start,line_end,asin,reviewer_id,profile_name,helpful_votes,
             total_votes,score,review_time_unix,review_time_utc,summary,review_text,text_encoding,
             validation_errors,raw_sha256 FROM incoming_review ON CONFLICT DO NOTHING''',(source_id,))
        conn.execute('''INSERT INTO product_edition(product_id)
            SELECT DISTINCT asin FROM incoming_review WHERE asin IS NOT NULL ON CONFLICT DO NOTHING''')
        conn.execute('''INSERT INTO crawl_manifest(asin,original_url)
            SELECT DISTINCT asin,'https://www.amazon.com/dp/'||asin FROM incoming_review
            WHERE asin IS NOT NULL ON CONFLICT DO NOTHING''')
        conn.execute('''INSERT INTO load_checkpoint(source_file_id,parser_version,last_record,run_id)
            VALUES (%s,%s,%s,%s) ON CONFLICT(source_file_id,parser_version) DO UPDATE SET
            last_record=excluded.last_record,run_id=excluded.run_id,updated_at=now()''',
            (source_id,VERSION,rows[-1][0],run_id))


def main():
    parser=argparse.ArgumentParser(description='Stream Amazon review records into compact-v2 PostgreSQL')
    parser.add_argument('--input',default='data/raw/movies.txt.gz')
    parser.add_argument('--batch-size',type=int,default=10000)
    parser.add_argument('--max-batches',type=int)
    parser.add_argument('--database',default='etl')
    args=parser.parse_args()
    from .local_db import dsn
    load(args.input,dsn(args.database),batch_size=args.batch_size,max_batches=args.max_batches)


if __name__=='__main__':
    main()
