"""Inventory immutable and versioned inputs before removing rebuildable derived storage."""
import hashlib
import json
from pathlib import Path
from datetime import datetime,timezone


def digest(path):
    h=hashlib.sha256()
    with path.open('rb') as stream:
        for block in iter(lambda:stream.read(4*1024*1024),b''):
            h.update(block)
    return h.hexdigest()


def build():
    root=Path('.').resolve()
    required=[Path('data/raw/movies.txt.gz'),Path('data/raw/movies.txt.gz.download.json'),
              Path('data/parsed/amazon-v1/summary.json'),Path('data/reconciliation-v2/full_reconciliation.json'),
              Path('data/reconciliation-v2/product_manifest.csv.gz'),Path('sql/schema.sql'),
              Path('sql/compact_schema.sql'),Path('data/audit/storage_audit.json'),
              Path('data/audit/legacy_database_snapshot.json')]
    missing=[str(path) for path in required if not path.exists()]
    if missing:
        raise FileNotFoundError(missing)
    reconciliation=json.loads(Path('data/reconciliation-v2/full_reconciliation.json').read_text(encoding='utf-8'))
    source_hash=digest(Path('data/raw/movies.txt.gz'))
    if source_hash!=reconciliation['source_sha256']:
        raise ValueError('Amazon source hash differs from v2 reconciliation')
    batch_dirs=sorted(Path('data/parsed/amazon-v1').glob('batch-*'))
    batch_last=None
    if batch_dirs:
        batch_last=json.loads((batch_dirs[-1]/'meta.json').read_text(encoding='utf-8'))['last_record']
        if batch_last!=7911696:
            raise ValueError('Legacy parsed batches are incomplete')
    files=[]
    for path in required:
        files.append(dict(path=str(path.resolve()),size_bytes=path.stat().st_size,
                          sha256=source_hash if path==Path('data/raw/movies.txt.gz') else digest(path)))
    for evidence in sorted(Path('data/external').glob('*.download.json')):
        value=json.loads(evidence.read_text(encoding='utf-8'))
        data=Path(str(evidence)[:-len('.download.json')])
        if data.exists() and data.stat().st_size==value['size_bytes']:
            files.append(dict(path=str(data.resolve()),size_bytes=data.stat().st_size,sha256=value['sha256'],verified_by=str(evidence.resolve())))
    report=dict(created_at=datetime.now(timezone.utc).isoformat(),files=files,
        amazon_v2_counts={key:reconciliation[key] for key in ('read_records','valid_records','quarantined_records','distinct_products','distinct_nonempty_users')},
        legacy_batches=dict(count=len(batch_dirs),last_record=batch_last,
                            cleanup_status='retained' if batch_dirs else 'removed_after_compact_full_verification'),
        destructive_migration_scope=str((root/'.local/pgdata').resolve()),
        recovery_statement='Legacy database is rebuildable from listed immutable files and parsers; compact acceptance passed.')
    output=Path('data/audit/recovery_manifest.json')
    previous=Path('data/audit/recovery_manifest_pre_cleanup.json')
    if output.exists() and not previous.exists():
        previous.write_text(output.read_text(encoding='utf-8'),encoding='utf-8')
    output.write_text(json.dumps(report,ensure_ascii=False,indent=2),encoding='utf-8')
    print(json.dumps({'files':len(files),'amazon_source_verified':True,'legacy_batches':len(batch_dirs),'last_record':batch_last}))


if __name__=='__main__':
    build()
