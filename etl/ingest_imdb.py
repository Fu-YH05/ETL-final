"""Versioned IMDb staging, filtered to movie-like works plausibly relevant to 2012 reviews."""
from datetime import datetime,timezone
import gzip
import json
from pathlib import Path
from uuid import uuid4
import hashlib
import shutil
from .download import download
from .local_db import dsn

ROOT=Path(__file__).resolve().parents[1]
VERSION='imdb-v1'
FILES=('title.basics','title.crew','title.principals','name.basics','title.akas')


def values(row):
    return {key:None if value=='\\N' else value for key,value in row.items()}


def integer(value):
    return int(value) if value is not None else None


def array(value):
    return value.split(',') if value else []


def ingest():
    import psycopg
    from psycopg.types.json import Jsonb
    with psycopg.connect(dsn(),autocommit=True) as conn:
        if not conn.execute('SELECT pg_try_advisory_lock(234156892)').fetchone()[0]:
            raise RuntimeError('IMDb importer already running')
        conn.execute((ROOT/'sql/external.sql').read_text(encoding='utf-8'))
        report=dict(source='IMDb Non-Commercial Datasets',license='personal/non-commercial; retain source files locally',files={})
        title_ids=set(row[0] for row in conn.execute('SELECT tconst FROM external_title'))
        people=set()
        for dataset in FILES:
            path=ROOT/f'data/external/{dataset}.tsv.gz'
            source=download(f'https://datasets.imdbws.com/{dataset}.tsv.gz',path)
            if dataset=='name.basics':
                people=set(row[0] for row in conn.execute('SELECT DISTINCT unnest(directors) FROM external_title'))
                people.update(row[0] for row in conn.execute('SELECT DISTINCT nconst FROM external_credit'))
            run_id=uuid4()
            conn.execute("INSERT INTO etl_run(run_id,job_name,rule_version,status) VALUES (%s,%s,%s,'running')",(run_id,'ingest_'+dataset,VERSION))
            conn.execute('''INSERT INTO source_file_version(sha256,source_url,local_path,size_bytes,downloaded_at,observed_at,parser_version)
                VALUES (%s,%s,%s,%s,%s,now(),%s) ON CONFLICT DO NOTHING''',
                (source['sha256'],source['url'],str(path),source['size_bytes'],source['downloaded_at'],VERSION))
            previous=conn.execute('SELECT last_line FROM external_checkpoint WHERE file_sha256=%s AND importer_version=%s',(source['sha256'],VERSION)).fetchone()
            checkpoint=previous[0] if previous else 1
            conn.execute('CREATE TEMP TABLE ext_incoming(p jsonb)')
            batch=[]
            last=1
            selected=0
            try:
                with gzip.open(path,'rb') as stream:
                    header=next(stream).decode('utf-8').rstrip('\r\n').split('\t')
                    for line_no,raw in enumerate(stream,2):
                        last=line_no
                        if line_no<=checkpoint:
                            continue
                        parts=raw.decode('utf-8').rstrip('\r\n').split('\t')
                        if len(parts)!=len(header):
                            raise ValueError(f'{dataset}: malformed row at {line_no}')
                        row=values(dict(zip(header,parts)))
                        keep=False
                        if dataset=='title.basics':
                            year=integer(row['startYear'])
                            keep=row['titleType'] in ('movie','tvMovie','video','short') and (year is None or year<=2012)
                            if keep:
                                title_ids.add(row['tconst'])
                        elif dataset=='name.basics':
                            keep=row['nconst'] in people
                        else:
                            keep=row.get('tconst',row.get('titleId')) in title_ids
                        if keep:
                            selected+=1
                            batch.append(dict(row=row,line=line_no,raw_sha256=hashlib.sha256(raw).hexdigest(),
                                sid=f"imdb:{source['sha256']}:{line_no}"))
                        if line_no%20000==0:
                            flush(conn,dataset,batch,source,run_id,line_no,Jsonb)
                            batch=[]
                            print(json.dumps(dict(dataset=dataset,line=line_no,selected_this_run=selected)),flush=True)
                    flush(conn,dataset,batch,source,run_id,last,Jsonb)
                conn.execute("UPDATE etl_run SET status='success',finished_at=now() WHERE run_id=%s",(run_id,))
                report['files'][dataset]=dict(sha256=source['sha256'],rows_read=last-1,selected_this_run=selected)
            except BaseException:
                conn.execute("UPDATE etl_run SET status='failed',finished_at=now() WHERE run_id=%s",(run_id,))
                raise
            finally:
                conn.execute('DROP TABLE ext_incoming')
        report['completed_at']=datetime.now(timezone.utc).isoformat()
        report['titles']=len(title_ids)
        (ROOT/'data/imdb_statistics.json').write_text(json.dumps(report,indent=2),encoding='utf-8')
        return report


def flush(conn,dataset,batch,source,run_id,last,Jsonb):
    if shutil.disk_usage(ROOT).free < 8*1024**3:
        raise OSError('Less than 8 GiB free; stop external import safely')
    with conn.transaction():
        conn.execute('TRUNCATE ext_incoming')
        with conn.cursor().copy('COPY ext_incoming(p) FROM STDIN') as copy:
            for item in batch:
                copy.write_row((Jsonb(item),))
        conn.execute('''INSERT INTO source_record(source_record_id,source_type,file_sha256,locator,raw_sha256,acquired_at,run_id)
            SELECT p->>'sid',%s,%s,jsonb_build_object('line',p->'line','dataset',%s::text),p->>'raw_sha256',%s,%s
            FROM ext_incoming ON CONFLICT DO NOTHING''',
            ('imdb_'+dataset,source['sha256'],dataset,source['downloaded_at'],run_id))
        if dataset=='title.basics':
            conn.execute('''INSERT INTO external_title(tconst,title_type,primary_title,original_title,start_year,runtime_minutes,genres,source_record_id)
                SELECT p->'row'->>'tconst',p->'row'->>'titleType',p->'row'->>'primaryTitle',p->'row'->>'originalTitle',
                (p->'row'->>'startYear')::integer,(p->'row'->>'runtimeMinutes')::integer,string_to_array(p->'row'->>'genres',','),p->>'sid'
                FROM ext_incoming ON CONFLICT(tconst) DO UPDATE SET title_type=excluded.title_type,
                primary_title=excluded.primary_title,original_title=excluded.original_title,start_year=excluded.start_year,
                runtime_minutes=excluded.runtime_minutes,genres=excluded.genres,source_record_id=excluded.source_record_id''')
        elif dataset=='title.crew':
            conn.execute('''UPDATE external_title t SET directors=string_to_array(p->'row'->>'directors',','),crew_source_record_id=p->>'sid'
                FROM ext_incoming i WHERE t.tconst=i.p->'row'->>'tconst' ''')
        elif dataset=='title.principals':
            conn.execute('''INSERT INTO external_credit(tconst,ordering,nconst,category,job,characters,source_record_id)
                SELECT p->'row'->>'tconst',(p->'row'->>'ordering')::integer,p->'row'->>'nconst',p->'row'->>'category',
                p->'row'->>'job',(p->'row'->>'characters')::jsonb,p->>'sid' FROM ext_incoming
                ON CONFLICT(tconst,ordering) DO UPDATE SET nconst=excluded.nconst,category=excluded.category,
                job=excluded.job,characters=excluded.characters,source_record_id=excluded.source_record_id''')
        elif dataset=='name.basics':
            conn.execute('''INSERT INTO external_person(nconst,primary_name,birth_year,death_year,professions,known_for_titles,source_record_id)
                SELECT p->'row'->>'nconst',p->'row'->>'primaryName',(p->'row'->>'birthYear')::integer,
                (p->'row'->>'deathYear')::integer,string_to_array(p->'row'->>'primaryProfession',','),
                string_to_array(p->'row'->>'knownForTitles',','),p->>'sid' FROM ext_incoming
                ON CONFLICT(nconst) DO UPDATE SET primary_name=excluded.primary_name,birth_year=excluded.birth_year,
                death_year=excluded.death_year,professions=excluded.professions,known_for_titles=excluded.known_for_titles,
                source_record_id=excluded.source_record_id''')
        else:
            conn.execute('''INSERT INTO external_title_alias(tconst,ordering,title,region,language,types,attributes,is_original,source_record_id)
                SELECT p->'row'->>'titleId',(p->'row'->>'ordering')::integer,p->'row'->>'title',p->'row'->>'region',
                p->'row'->>'language',string_to_array(p->'row'->>'types',','),string_to_array(p->'row'->>'attributes',','),
                (p->'row'->>'isOriginalTitle')::boolean,p->>'sid' FROM ext_incoming
                ON CONFLICT(tconst,ordering) DO UPDATE SET title=excluded.title,region=excluded.region,
                language=excluded.language,types=excluded.types,attributes=excluded.attributes,
                is_original=excluded.is_original,source_record_id=excluded.source_record_id''')
        conn.execute('''INSERT INTO external_checkpoint(file_sha256,importer_version,last_line,run_id)
            VALUES (%s,%s,%s,%s) ON CONFLICT(file_sha256,importer_version) DO UPDATE SET
            last_line=excluded.last_line,run_id=excluded.run_id''',(source['sha256'],VERSION,last,run_id))


if __name__=='__main__':
    print(json.dumps(ingest()),flush=True)
