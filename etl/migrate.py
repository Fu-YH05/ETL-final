"""Apply sql/migrations/*.sql in order; already-recorded schema_version rows are skipped."""
import json
import re
from pathlib import Path

from .local_db import dsn

ROOT = Path(__file__).resolve().parents[1]


def applied_versions(conn):
    return {row[0] for row in conn.execute('SELECT version FROM schema_version').fetchall()}


def migrate(dbname='etl'):
    import psycopg
    applied = []
    with psycopg.connect(dsn(dbname), autocommit=True) as conn:
        if conn.execute("SELECT to_regclass('public.schema_version')").fetchone()[0] is None:
            conn.execute((ROOT / 'sql/compact_schema.sql').read_text(encoding='utf-8'))
        done = applied_versions(conn)
        for path in sorted((ROOT / 'sql/migrations').glob('*.sql')):
            match = re.match(r'compact_(\d+)_', path.stem)
            if not match:
                continue
            version = f'compact-{match.group(1)}'
            if version in done:
                continue
            # Migration files carry their own BEGIN/COMMIT; autocommit executes them atomically.
            conn.execute(path.read_text(encoding='utf-8'))
            applied.append(version)
        versions = sorted(applied_versions(conn))
    return dict(database=dbname, applied=applied, versions=versions)


if __name__ == '__main__':
    import argparse
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--database', default='etl')
    args = parser.parse_args()
    print(json.dumps(migrate(args.database)))
