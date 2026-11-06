"""Stream-hash immutable raw inputs against a committed manifest."""
import argparse
import hashlib
import json
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
RAW_FILE = ROOT / 'data/raw/movies.txt.gz'
MANIFEST = ROOT / 'config/raw_manifest.json'


def sha256(path, chunk_size=8 * 1024 * 1024):
    digest = hashlib.sha256()
    with path.open('rb') as stream:
        for chunk in iter(lambda: stream.read(chunk_size), b''):
            digest.update(chunk)
    return digest.hexdigest()


def run(record=False):
    if not RAW_FILE.is_file():
        raise FileNotFoundError(RAW_FILE)
    current = {
        'path': str(RAW_FILE.relative_to(ROOT)).replace('\\', '/'),
        'size_bytes': RAW_FILE.stat().st_size,
        'sha256': sha256(RAW_FILE),
    }
    if record:
        MANIFEST.parent.mkdir(parents=True, exist_ok=True)
        MANIFEST.write_text(json.dumps(current, indent=2), encoding='utf-8')
        print(json.dumps({'status': 'recorded', **current}))
        return
    if not MANIFEST.exists():
        raise FileNotFoundError(
            f'committed raw manifest missing: {MANIFEST}; '
            'run explicitly with --record-manifest only after independently verifying the source'
        )
    expected = json.loads(MANIFEST.read_text(encoding='utf-8'))
    if expected != current:
        raise ValueError(f'raw input differs from committed manifest: {current}')
    print(json.dumps({'status': 'verified', **current}))


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--record-manifest', action='store_true',
                        help='explicitly replace the committed baseline after independent verification')
    args = parser.parse_args()
    run(record=args.record_manifest)
