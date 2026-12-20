"""从 Wikidata SPARQL 采集 P577 上映/发行日期语句，支持断点续采。"""
import json
import time
import urllib.error
import urllib.parse
import urllib.request
from datetime import datetime, timezone
from pathlib import Path

ENDPOINT = 'https://query.wikidata.org/sparql'
USER_AGENT = 'ETL-course-project/1.0 (data-warehouse coursework; contact: coursework@example.invalid)'
BATCH = 60
# ?statement 一并返回，新增批次可以直接使用语句 URI 作为事件标识。
QUERY = '''SELECT ?tconst ?film ?statement ?date ?precision ?location ?jurisdiction WHERE {
  VALUES ?tconst { %s }
  ?film wdt:P345 ?tconst .
  ?film p:P577 ?statement .
  ?statement psv:P577 ?valuenode .
  ?valuenode wikibase:timeValue ?date ; wikibase:timePrecision ?precision .
  OPTIONAL { ?statement pq:P291 ?location . }
  OPTIONAL { ?statement pq:P1001 ?jurisdiction . }
}'''


def fetch(tconsts, timeout=180):
    query = QUERY % ' '.join(f'"{t}"' for t in tconsts)
    data = urllib.parse.urlencode({'query': query, 'format': 'json'}).encode()
    request = urllib.request.Request(ENDPOINT, data=data, headers={
        'User-Agent': USER_AGENT, 'Accept': 'application/sparql-results+json',
        'Content-Type': 'application/x-www-form-urlencoded'})
    for attempt in range(5):
        try:
            with urllib.request.urlopen(request, timeout=timeout) as response:
                return query, json.load(response)
        except urllib.error.HTTPError as error:
            if error.code in (429, 500, 502, 503, 504) and attempt < 4:
                time.sleep(15 * (attempt + 1))
                continue
            raise
        except (urllib.error.URLError, TimeoutError):
            if attempt < 4:
                time.sleep(10 * (attempt + 1))
                continue
            raise
    raise RuntimeError('SPARQL 重试次数已用尽')


def collect(tconsts, directory, batch=BATCH, pause=1.5):
    """按批采集并落盘；已存在的批次文件直接跳过，保证可断点续跑。"""
    directory = Path(directory)
    (directory / 'batches').mkdir(parents=True, exist_ok=True)
    ordered = sorted(set(tconsts))
    (directory / 'index.json').write_text(json.dumps(
        dict(total=len(ordered), batch=batch, tconsts=ordered), ensure_ascii=False), encoding='utf-8')
    total = (len(ordered) + batch - 1) // batch
    for number, start in enumerate(range(0, len(ordered), batch), 1):
        target = directory / 'batches' / f'batch-{number:04d}.json'
        if target.exists():
            continue
        chunk = ordered[start:start + batch]
        query, payload = fetch(chunk)
        document = dict(batch=number, tconsts=chunk,
                        retrieved_at=datetime.now(timezone.utc).isoformat(), query=query,
                        rows=[{k: v['value'] for k, v in binding.items()}
                              for binding in payload['results']['bindings']])
        temp = target.with_suffix('.tmp')
        temp.write_text(json.dumps(document, ensure_ascii=False), encoding='utf-8')
        temp.replace(target)
        print(f'{number}/{total} 行数={len(document["rows"])}', flush=True)
        time.sleep(pause)
    return total


def package(source, mapping):
    """把采集目录打包为可离线构建的归档：batches.jsonl.gz + movies.json.gz。"""
    import gzip
    source = Path(source)
    batches = load_batches(source)
    with gzip.GzipFile(source / 'batches.jsonl.gz', 'wb', mtime=0) as handle:
        for batch in batches:
            handle.write((json.dumps(batch, ensure_ascii=False) + '\n').encode('utf-8'))
    with gzip.GzipFile(source / 'movies.json.gz', 'wb', mtime=0) as handle:
        handle.write(json.dumps(mapping, ensure_ascii=False).encode('utf-8'))
    return len(batches), len(mapping)


def load_batches(directory):
    """读取批次：优先逐批文件（采集现场），其次归档的 batches.jsonl.gz。"""
    path = Path(directory)
    batch_dir = path / 'batches'
    if batch_dir.exists():
        files = sorted(batch_dir.glob('batch-*.json'))
        if files:
            return [json.loads(item.read_text(encoding='utf-8')) for item in files]
    import gzip
    with gzip.open(path / 'batches.jsonl.gz', 'rt', encoding='utf-8') as handle:
        return [json.loads(line) for line in handle]