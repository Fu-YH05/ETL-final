"""Import immutable product-page evidence batches from ``data/incoming``.

Each JSON or JSONL record points to a response snapshot under ``data/``. The
importer verifies its hash, independently classifies the response, and
idempotently writes source, attempt, manifest, and product evidence rows. It
never performs network requests.
"""
from collections import Counter
from datetime import datetime
import gzip
import hashlib
import json
import os
from pathlib import Path
import re
from uuid import NAMESPACE_URL, uuid4, uuid5

from .crawl_products import inspect_page
from .local_db import dsn

ROOT = Path(__file__).resolve().parents[1]
DEFAULT_INCOMING = ROOT / 'data/incoming'
REPORT_DIR = ROOT / 'data/reports'
RULE_VERSION = 'incoming-evidence-v1'
ALLOWED_MODES = {'live', 'authorized_snapshot', 'third_party'}


def read_batch(path):
    """Return records from a JSON array/object or newline-delimited JSON file."""
    if path.suffix.lower() == '.jsonl':
        return [json.loads(line) for line in path.read_text(encoding='utf-8').splitlines()
                if line.strip()]
    value = json.loads(path.read_text(encoding='utf-8'))
    if isinstance(value, list):
        return value
    if isinstance(value, dict) and isinstance(value.get('records'), list):
        return value['records']
    if isinstance(value, dict):
        return [value]
    raise ValueError(f'unsupported batch structure: {path}')


def _snapshot(record, batch_path):
    raw_path = Path(record['snapshot_path'])
    if raw_path.is_absolute():
        path = raw_path.resolve()
    elif raw_path.parts and raw_path.parts[0].lower() == 'data':
        path = (ROOT / raw_path).resolve()
    else:
        path = (batch_path.parent / raw_path).resolve()
    try:
        path.relative_to((ROOT / 'data').resolve())
    except ValueError as exc:
        raise ValueError(f'snapshot must be under data/: {path}') from exc
    if not path.is_file():
        raise FileNotFoundError(path)
    stored = path.read_bytes()
    body = gzip.decompress(stored) if path.suffix.lower() == '.gz' else stored
    digest = hashlib.sha256(body).hexdigest()
    expected = record.get('content_sha256') or record.get('sha256')
    if expected and expected.lower() != digest:
        raise ValueError(f'snapshot hash mismatch for {path}')
    return path, body, digest


def validate_record(record, batch_path):
    asin = str(record.get('asin', '')).strip().upper()
    if not re.fullmatch(r'[A-Z0-9]{10}', asin):
        raise ValueError(f'invalid ASIN: {asin!r}')
    if not record.get('original_url'):
        raise ValueError(f'original_url required for {asin}')
    try:
        status_code = int(record['http_status'])
    except (KeyError, TypeError, ValueError) as exc:
        raise ValueError(f'integer http_status required for {asin}') from exc
    fetched_at = str(record.get('fetched_at', ''))
    try:
        datetime.fromisoformat(fetched_at.replace('Z', '+00:00'))
    except ValueError as exc:
        raise ValueError(f'ISO-8601 fetched_at required for {asin}') from exc
    mode = record.get('crawl_mode', 'authorized_snapshot')
    if mode not in ALLOWED_MODES:
        raise ValueError(f'invalid crawl_mode for {asin}: {mode}')
    path, body, digest = _snapshot(record, batch_path)
    status, detail = inspect_page(body, asin, status_code)
    return dict(record, asin=asin, http_status=status_code, fetched_at=fetched_at,
                crawl_mode=mode, resolved_snapshot_path=path, body=body,
                content_sha256=digest, derived_status=status, derived_detail=detail)


def import_one(conn, record, batch_path):
    from psycopg.types.json import Jsonb

    item = validate_record(record, batch_path)
    asin = item['asin']
    if not conn.execute('SELECT 1 FROM crawl_manifest WHERE asin=%s', (asin,)).fetchone():
        raise ValueError(f'ASIN is not in the complete crawl manifest: {asin}')
    identity = f"incoming:{asin}:{item['content_sha256']}:{item['fetched_at']}"
    source_id = uuid5(NAMESPACE_URL, identity)
    if conn.execute('SELECT 1 FROM crawl_attempt WHERE source_record_id=%s', (source_id,)).fetchone():
        return 'skipped_existing'
    attempt_no = conn.execute(
        'SELECT coalesce(max(attempt_no),0)+1 FROM crawl_attempt WHERE asin=%s', (asin,)
    ).fetchone()[0]
    final_url = item.get('final_url') or item['original_url']
    locator = {'original_url': item['original_url'], 'final_url': final_url,
               'batch_path': str(batch_path.relative_to(ROOT)).replace('\\', '/'),
               'headers': item.get('headers', {})}
    snapshot_path = str(item['resolved_snapshot_path'].relative_to(ROOT)).replace('\\', '/')
    conn.execute('''INSERT INTO source_record
        (source_record_id,source_type,locator,raw_hash,acquired_at,snapshot_path)
        VALUES (%s,'incoming_product_page',%s,%s,%s,%s)''',
        (source_id, Jsonb(locator), item['content_sha256'], item['fetched_at'], snapshot_path))
    conn.execute('''INSERT INTO crawl_attempt
        (attempt_id,asin,attempt_no,source_record_id,original_url,final_url,status,
         http_status,requested_at,reason,redirect_chain)
        VALUES (%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s)''',
        (uuid5(NAMESPACE_URL, identity + ':attempt'), asin, attempt_no, source_id,
         item['original_url'], final_url, item['derived_status'],
         item['http_status'], item['fetched_at'], item['derived_detail'].get('reason'),
         Jsonb(item.get('redirect_chain', []))))
    conn.execute('''UPDATE crawl_manifest SET status=%s,reason=%s,final_url=%s,
        http_status=%s,attempts=%s,fetched_at=%s,snapshot_path=%s,content_hash=%s,
        crawl_mode=%s,updated_at=now() WHERE asin=%s''',
        (item['derived_status'], item['derived_detail'].get('reason'), final_url,
         item['http_status'], attempt_no, item['fetched_at'], snapshot_path,
         item['content_sha256'], item['crawl_mode'], asin))
    if item['derived_status'] == 'success':
        conn.execute('''UPDATE product_edition SET title_raw=%s,classification=%s,
            classification_evidence=%s,missing_reason=NULL WHERE product_id=%s''',
            (item['derived_detail']['title'], item['derived_detail']['classification'],
             Jsonb({'source_record_id': str(source_id), 'rule_version': RULE_VERSION,
                    'extraction': item['derived_detail']}), asin))
    return item['derived_status']


def run(incoming=None):
    import psycopg
    from psycopg.types.json import Jsonb

    incoming = Path(incoming or os.environ.get('ETL_INCOMING_DIR', DEFAULT_INCOMING))
    files = sorted([*incoming.glob('*.json'), *incoming.glob('*.jsonl')]) if incoming.is_dir() else []
    records = [(path, row) for path in files for row in read_batch(path)]
    if not records:
        print(json.dumps({'status': 'success', 'files': 0, 'records': 0,
                          'message': 'no new evidence batches'}))
        return
    run_id = uuid4()
    orchestrator = os.environ.get('ETL_ORCHESTRATOR_RUN_ID')
    counts = Counter()
    with psycopg.connect(dsn('etl'), autocommit=True) as conn:
        conn.execute('''INSERT INTO etl_run(run_id,job_name,rule_version,status,counters)
            VALUES (%s,'incoming_evidence',%s,'running',%s)''',
            (run_id, RULE_VERSION, Jsonb({'orchestrator_run_id': orchestrator})))
        try:
            for path, record in records:
                with conn.transaction():
                    counts[import_one(conn, record, path)] += 1
            counters = {'files': len(files), 'records': len(records), **counts,
                        'orchestrator_run_id': orchestrator,
                        'implementation_version': RULE_VERSION}
            conn.execute("UPDATE etl_run SET status='success',finished_at=now(),counters=%s WHERE run_id=%s",
                         (Jsonb(counters), run_id))
        except BaseException:
            conn.execute("UPDATE etl_run SET status='failed',finished_at=now(),counters=%s WHERE run_id=%s",
                         (Jsonb({'orchestrator_run_id': orchestrator, **counts}), run_id))
            raise
    REPORT_DIR.mkdir(parents=True, exist_ok=True)
    report = REPORT_DIR / f'incoming_evidence_{run_id}.json'
    report.write_text(json.dumps({'run_id': str(run_id), **counters}, indent=2), encoding='utf-8')
    print(json.dumps({'run_id': str(run_id), **counters}, sort_keys=True))


if __name__ == '__main__':
    run()
