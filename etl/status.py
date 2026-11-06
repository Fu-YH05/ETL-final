"""Read saved progress without expensive full-table counts."""
from datetime import datetime,timezone
import json
from pathlib import Path

ROOT=Path(__file__).resolve().parents[1]


def process_alive(pid):
    import os
    if os.name!='nt':
        return None
    import ctypes
    from ctypes import wintypes
    api=ctypes.WinDLL('kernel32',use_last_error=True)
    api.OpenProcess.argtypes=[wintypes.DWORD,wintypes.BOOL,wintypes.DWORD]
    api.OpenProcess.restype=wintypes.HANDLE
    api.GetExitCodeProcess.argtypes=[wintypes.HANDLE,ctypes.POINTER(wintypes.DWORD)]
    api.CloseHandle.argtypes=[wintypes.HANDLE]
    handle=api.OpenProcess(0x1000,False,pid)
    if not handle:
        return False if ctypes.get_last_error()==87 else None
    try:
        code=wintypes.DWORD()
        if not api.GetExitCodeProcess(handle,ctypes.byref(code)):
            return None
        return code.value==259
    finally:
        api.CloseHandle(handle)


def status():
    report=dict(checked_at=datetime.now(timezone.utc).isoformat())
    for label,name in [('pipeline','pipeline_status.json'),('reviews_download','raw/movies.txt.gz.progress.json'),
                       ('review_statistics','full_statistics.json'),('database_acceptance','database-verification.json'),
                       ('external_statistics','imdb_statistics.json')]:
        path=ROOT/'data'/name
        if path.exists():
            report[label]=json.loads(path.read_text(encoding='utf-8'))
    progress=report.get('reviews_download')
    pipeline=report.get('pipeline')
    if pipeline and pipeline.get('pid'):
        pipeline['process_alive']=process_alive(pipeline['pid'])
        if pipeline.get('status')=='running' and pipeline['process_alive'] is False:
            pipeline['effective_status']='interrupted'
            pipeline['notice']='Saved running state is stale; the process has exited'
    if progress:
        progress['percent']=round(100*progress['downloaded']/progress['total'],2)
    try:
        import psycopg
        from .local_db import dsn
        with psycopg.connect(dsn(),connect_timeout=3) as conn:
            report['recent_runs']=[dict(job=row[0],status=row[1],started_at=row[2].isoformat()) for row in conn.execute(
                'SELECT job_name,status,started_at FROM etl_run ORDER BY started_at DESC LIMIT 8')]
            if conn.execute("SELECT to_regclass('external_checkpoint')").fetchone()[0]:
                report['external_checkpoints']=[dict(source_url=row[0],last_line=row[1]) for row in conn.execute(
                    'SELECT s.source_url,c.last_line FROM external_checkpoint c JOIN source_file_version s ON s.sha256=c.file_sha256')]
    except Exception as exc:
        report['database_status_error']=str(exc)
    print(json.dumps(report,ensure_ascii=False,indent=2))


if __name__=='__main__':
    status()
