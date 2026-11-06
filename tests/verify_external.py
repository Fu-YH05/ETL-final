"""Exercise all five external staging SQL branches, then roll back fictional rows."""
import json
from uuid import uuid4
import psycopg
from psycopg.types.json import Jsonb
from etl.local_db import ROOT,dsn
from etl.ingest_imdb import flush


def verify():
    connection=dsn('etl_acceptance')
    source=dict(sha256='f'*64,downloaded_at='2000-01-01T00:00:00+00:00')
    run_id=uuid4()
    class RollbackFixture(Exception):
        pass
    with psycopg.connect(connection,autocommit=True) as conn:
        conn.execute((ROOT/'sql/external.sql').read_text(encoding='utf-8'))
        try:
            with conn.transaction():
                conn.execute("INSERT INTO etl_run(run_id,job_name,rule_version,status) VALUES (%s,'external_test','test','running')",(run_id,))
                conn.execute("INSERT INTO source_file_version(sha256,local_path,size_bytes,observed_at,parser_version) VALUES (%s,'synthetic',0,now(),'test')",(source['sha256'],))
                conn.execute('CREATE TEMP TABLE ext_incoming(p jsonb)')
                rows=[
                    ('title.basics',dict(tconst='synthetic:W1',titleType='movie',primaryTitle='Test',originalTitle='Test',startYear='1999',runtimeMinutes='90',genres='Drama')),
                    ('title.crew',dict(tconst='synthetic:W1',directors='synthetic:N1')),
                    ('title.principals',dict(tconst='synthetic:W1',ordering='1',nconst='synthetic:N1',category='director',job=None,characters=None)),
                    ('name.basics',dict(nconst='synthetic:N1',primaryName='Test Person',birthYear=None,deathYear=None,primaryProfession='director',knownForTitles='synthetic:W1')),
                    ('title.akas',dict(titleId='synthetic:W1',ordering='1',title='Test Alias',region='US',language='en',types='alternative',attributes=None,isOriginalTitle='0'))]
                for n,(dataset,row) in enumerate(rows,2):
                    batch=[dict(row=row,line=n,raw_sha256='0'*64,sid=f'synthetic:external:{n}')]
                    flush(conn,dataset,batch,source,run_id,n,Jsonb)
                    flush(conn,dataset,batch,source,run_id,n,Jsonb)
                assert conn.execute("SELECT count(*) FROM external_title WHERE tconst='synthetic:W1'").fetchone()[0]==1
                assert conn.execute("SELECT directors FROM external_title WHERE tconst='synthetic:W1'").fetchone()[0]==['synthetic:N1']
                assert conn.execute("SELECT count(*) FROM external_credit WHERE tconst='synthetic:W1'").fetchone()[0]==1
                assert conn.execute("SELECT primary_name FROM external_person WHERE nconst='synthetic:N1'").fetchone()[0]=='Test Person'
                assert conn.execute("SELECT title FROM external_title_alias WHERE tconst='synthetic:W1'").fetchone()[0]=='Test Alias'
                raise RollbackFixture()
        except RollbackFixture:
            pass
        assert conn.execute("SELECT count(*) FROM source_record WHERE source_record_id LIKE 'synthetic:external:%%'").fetchone()[0]==0
    print(json.dumps(dict(external_staging_sql='passed',branches=5,idempotence='passed',synthetic_rows='rolled_back')))


if __name__=='__main__':
    verify()
