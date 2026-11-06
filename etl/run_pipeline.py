"""Execute the authorized acquisition sequence, retaining progress and failure evidence."""
from datetime import datetime,timezone
import json
import os
from pathlib import Path
import subprocess
import sys
from .download_ranges import download_ranges
from .parse_reviews import run,write_json
from .load_reviews import load
from .local_db import dsn,setup
from .export_manifest import export
from .crawl_products import crawl

ROOT=Path(__file__).resolve().parents[1]


def main():
    policy_path=ROOT/'config/execution_policy.json'
    if policy_path.exists():
        policy=json.loads(policy_path.read_text(encoding='utf-8'))
        if not policy.get('legacy_pipeline_enabled',False):
            raise RuntimeError('Legacy bulk pipeline retired. Follow docs/作业要求对照与执行方案.md; do not restart broad IMDb imports.')
    logs=ROOT/'data/logs'
    logs.mkdir(parents=True,exist_ok=True)
    status=ROOT/'data/pipeline_status.json'
    lock=ROOT/'data/.pipeline.lock'
    handle=lock.open('x',encoding='utf-8')
    handle.write(str(os.getpid()))
    handle.close()
    state=dict(pid=os.getpid(),started_at=datetime.now(timezone.utc).isoformat(),history=[],imdb={})
    def update(stage,result='running',**extra):
        state.update(stage=stage,status=result,updated_at=datetime.now(timezone.utc).isoformat(),**extra)
        state['history'].append(dict(stage=stage,status=result,at=state['updated_at']))
        write_json(status.with_suffix('.tmp'),state)
        status.with_suffix('.tmp').replace(status)
        print(json.dumps(dict(stage=stage,status=result)),flush=True)
    external=None
    try:
        update('database')
        setup()
        verification=json.loads((ROOT/'data/database-verification.json').read_text(encoding='utf-8'))
        if verification['status']!='passed':
            raise ValueError('Sample database acceptance required before full-data execution')
        import psycopg
        with psycopg.connect(dsn(),autocommit=True) as conn:
            external_running=not conn.execute('SELECT pg_try_advisory_lock(234156892)').fetchone()[0]
        if external_running:
            state['imdb']=dict(status='running',attached=True,log=str(logs/'imdb.log'))
        else:
            with (logs/'imdb.log').open('a',encoding='utf-8') as stdout, (logs/'imdb-errors.log').open('a',encoding='utf-8') as stderr:
                external=subprocess.Popen([sys.executable,'-u','-m','etl.ingest_imdb'],cwd=ROOT,
                    stdout=stdout,stderr=stderr,creationflags=getattr(subprocess,'CREATE_NO_WINDOW',0))
            state['imdb']=dict(pid=external.pid,status='running',log=str(logs/'imdb.log'))
        update('download_reviews')
        download_ranges('https://snap.stanford.edu/data/movies.txt.gz',ROOT/'data/raw/movies.txt.gz')
        update('parse_reviews')
        run(ROOT/'data/raw/movies.txt.gz',ROOT/'data/parsed/amazon-v1',batch_size=10000,compress=True)
        update('load_reviews')
        load(ROOT/'data/parsed/amazon-v1',dsn())
        update('export_manifest')
        export()
        update('crawl_small_batch')
        crawl(limit=10,delay=3)
        export()
        update('wait_external')
        if external:
            code=external.wait()
        else:
            with psycopg.connect(dsn(),autocommit=True) as conn:
                conn.execute('SELECT pg_advisory_lock(234156892)')
            code=0 if (ROOT/'data/imdb_statistics.json').exists() else 1
        state['imdb']['status']='completed' if code==0 else 'failed'
        if code:
            raise RuntimeError('External import failed; inspect imdb-errors.log')
        update('completed','success')
    except BaseException as exc:
        if external:
            code=external.poll()
            state['imdb']['status']='running' if code is None else ('completed' if code==0 else 'failed')
        update(state.get('stage','startup'),'failed',error=str(exc))
        raise
    finally:
        lock.unlink(missing_ok=True)


if __name__=='__main__':
    main()
