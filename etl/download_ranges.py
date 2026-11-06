"""Bounded parallel ranges for immutable public bulk files, with resumable chunks."""
from concurrent.futures import ThreadPoolExecutor,wait
from datetime import datetime,timezone
import json
from pathlib import Path
import time
import urllib.request
from .parse_reviews import sha256,write_json


def download_ranges(url,target,workers=8,chunk_size=16*1024*1024):
    if not 1<=workers<=8:
        raise ValueError('At most eight connections')
    target=Path(target).resolve()
    target.parent.mkdir(parents=True,exist_ok=True)
    evidence=Path(str(target)+'.download.json')
    if target.exists():
        old=json.loads(evidence.read_text(encoding='utf-8'))
        if old['url']!=url or old['sha256']!=sha256(target):
            raise ValueError('Existing file/evidence differs')
        return old
    head=urllib.request.Request(url,method='HEAD',headers={'User-Agent':'CourseMovieETL/1.0'})
    with urllib.request.urlopen(head,timeout=60) as response:
        total=int(response.headers['Content-Length'])
        validator=response.headers.get('ETag') or response.headers.get('Last-Modified')
        if not validator or response.headers.get('Accept-Ranges')!='bytes':
            raise ValueError('Stable byte ranges required')
        source=dict(url=url,final_url=response.url,expected_bytes=total,validator=validator,
                    last_modified=response.headers.get('Last-Modified'),chunk_size=chunk_size,workers=workers)
    chunks=Path(str(target)+'.chunks')
    chunks.mkdir(exist_ok=True)
    state=chunks/'source.json'
    if state.exists():
        previous=json.loads(state.read_text(encoding='utf-8'))
        if any(previous[k]!=source[k] for k in ('url','expected_bytes','validator','chunk_size')):
            raise ValueError('Source changed; preserve old evidence and choose new target')
        source['started_at']=previous['started_at']
    else:
        source['started_at']=datetime.now(timezone.utc).isoformat()
        write_json(state,source)
    def transfer(index):
        start=index*chunk_size
        end=min(total-1,start+chunk_size-1)
        length=end-start+1
        final=chunks/f'{index:06d}.bin'
        meta=chunks/f'{index:06d}.json'
        partial=chunks/f'{index:06d}.part'
        if final.exists():
            old=json.loads(meta.read_text(encoding='utf-8'))
            if final.stat().st_size!=length or sha256(final)!=old['sha256']:
                raise ValueError('Corrupt downloaded chunk')
            return
        for attempt in range(6):
            try:
                offset=partial.stat().st_size if partial.exists() else 0
                if offset==length:
                    break
                request=urllib.request.Request(url,headers={'Range':f'bytes={start+offset}-{end}',
                    'If-Range':validator,'User-Agent':'CourseMovieETL/1.0','Accept-Encoding':'identity'})
                with urllib.request.urlopen(request,timeout=60) as response:
                    if response.status!=206 or response.headers.get('Content-Range')!=f'bytes {start+offset}-{end}/{total}':
                        raise ValueError('Range validator or range response changed')
                    with partial.open('ab') as stream:
                        while block:=response.read(256*1024):
                            stream.write(block)
                if partial.stat().st_size!=length:
                    raise IOError('Incomplete range')
                break
            except OSError:
                if attempt==5:
                    raise
                time.sleep(min(2**attempt,15))
        write_json(meta,dict(start=start,end=end,sha256=sha256(partial)))
        partial.replace(final)
    count=(total+chunk_size-1)//chunk_size
    with ThreadPoolExecutor(max_workers=workers) as pool:
        pending={pool.submit(transfer,n) for n in range(count)}
        while pending:
            done,pending=wait(pending,timeout=15)
            for future in done:
                future.result()
            size=sum(p.stat().st_size for p in chunks.iterdir() if p.suffix in ('.bin','.part'))
            progress=dict(downloaded=size,total=total,completed_chunks=count-len(pending),chunks=count,
                          updated_at=datetime.now(timezone.utc).isoformat())
            write_json(Path(str(target)+'.progress.json'),progress)
            print(json.dumps(progress),flush=True)
    assembled=Path(str(target)+'.assembling')
    import hashlib
    digest=hashlib.sha256()
    with assembled.open('wb') as stream:
        for index in range(count):
            with (chunks/f'{index:06d}.bin').open('rb') as chunk:
                while block:=chunk.read(1024*1024):
                    stream.write(block)
                    digest.update(block)
    source.update(sha256=digest.hexdigest(),size_bytes=assembled.stat().st_size,
                  downloaded_at=datetime.now(timezone.utc).isoformat(),transfer='bounded_byte_ranges')
    write_json(evidence,source)
    assembled.replace(target)
    return source
