"""Resume HTTP downloads with validators; publish evidence only after completion."""
import argparse
from datetime import datetime, timezone
import hashlib
import json
from pathlib import Path
import re
import time
import urllib.request
from .parse_reviews import sha256, write_json


def download(url, target, retries=5):
    target = Path(target).resolve()
    target.parent.mkdir(parents=True, exist_ok=True)
    evidence = Path(str(target)+'.download.json')
    part = Path(str(target)+'.part')
    state_path = Path(str(target)+'.partial.json')
    if target.exists():
        old = json.loads(evidence.read_text(encoding='utf-8'))
        if old['url'] != url or old['sha256'] != sha256(target):
            raise ValueError('Existing file/evidence differs; use another target')
        return old
    for attempt in range(retries):
        try:
            old = json.loads(state_path.read_text(encoding='utf-8')) if state_path.exists() else {}
            offset = part.stat().st_size if part.exists() else 0
            if offset and (old.get('url') != url or not old.get('validator')):
                raise ValueError('Partial download has no matching validator; choose a new target')
            headers = {'User-Agent':'CourseETL/1.0 (academic data integration)'}
            if offset:
                headers.update(Range=f'bytes={offset}-', **{'If-Range':old['validator']})
            with urllib.request.urlopen(urllib.request.Request(url,headers=headers),timeout=60) as response:
                etag, modified = response.headers.get('ETag'), response.headers.get('Last-Modified')
                validator = etag if etag and not etag.startswith('W/') else modified
                if response.status == 206:
                    match = re.fullmatch(r'bytes (\d+)-(\d+)/(\d+)',response.headers.get('Content-Range',''))
                    if not match or int(match[1]) != offset:
                        raise ValueError('Unexpected Content-Range')
                    total = int(match[3])
                elif response.status == 200:
                    offset = 0  # Server ignored Range or source changed: restart, never append.
                    total = int(response.headers['Content-Length']) if response.headers.get('Content-Length') else None
                else:
                    raise ValueError(f'Unexpected HTTP status {response.status}')
                state = dict(url=url,final_url=response.url,validator=validator,etag=etag,last_modified=modified,
                             expected_bytes=total,started_at=old.get('started_at',datetime.now(timezone.utc).isoformat()))
                write_json(state_path,state)
                last = time.monotonic()
                with part.open('ab' if offset else 'wb') as stream:
                    while True:
                        block = response.read(1024*1024)
                        if not block:
                            break
                        stream.write(block)
                        offset += len(block)
                        if time.monotonic()-last >= 15:
                            print(json.dumps({'target':str(target),'downloaded':offset,'total':total}),flush=True)
                            last=time.monotonic()
                if total is not None and offset != total:
                    raise IOError(f'Incomplete download: {offset}/{total}')
                state.update(downloaded_at=datetime.now(timezone.utc).isoformat(),size_bytes=offset,
                             sha256=sha256(part),attempts_this_run=attempt+1)
                # Evidence first permits recovery if interrupted immediately before publish.
                write_json(evidence,state)
                part.replace(target)
                state_path.unlink(missing_ok=True)
                return state
        except (OSError, urllib.error.URLError) as exc:
            print(json.dumps({'attempt':attempt+1,'error':str(exc)}),flush=True)
            if attempt+1 == retries:
                raise
            time.sleep(min(2**attempt,15))


if __name__ == '__main__':
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--url',required=True)
    parser.add_argument('--output',required=True)
    args=parser.parse_args()
    print(json.dumps(download(args.url,args.output)),flush=True)
