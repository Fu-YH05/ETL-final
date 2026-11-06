"""Local runner that executes the amazon_movies_enrichment task sequence in order.

This is the same chain the Airflow DAG runs, for machines without Docker: it proves
the task order, double-run stability and mid-run failure recovery against the real
database.  Each invocation gets its own orchestrator run id (like a DAG run id) and
writes the module reports under data/reports/<db>/<orchestrator id>/.

Usage:
    python tools/run_enrichment_sequence.py --database etl
    python tools/run_enrichment_sequence.py --database etl --fail-after 3   # fault drill
"""
import argparse
import json
import os
import subprocess
import sys
from datetime import datetime, timezone
from pathlib import Path
from uuid import uuid4

ROOT = Path(__file__).resolve().parents[1]
SEQUENCE = [('migrate', 'migrate'), ('merge_movies', 'merge_movies'),
            ('merge_people', 'merge_people'), ('select_fields', 'select_fields'),
            ('lineage_report', 'lineage_report'), ('quality_gate', 'quality_gate')]
# Only the writing modules honor ETL_FAIL_AFTER_WRITES (read-only tasks ignore it).
WRITING_MODULES = {'merge_movies', 'merge_people', 'select_fields'}


def run_one(module, database, orchestrator_id, fail_after=None, index=None):
    env = dict(os.environ)
    env['ETL_ORCHESTRATOR_RUN_ID'] = orchestrator_id
    env['ETL_REPORT_SUBDIR'] = orchestrator_id
    if fail_after is not None and index is not None and index >= fail_after \
            and module in WRITING_MODULES:
        env['ETL_FAIL_AFTER_WRITES'] = '3'
    import shutil
    exe = sys.executable or shutil.which('python') or 'python3'
    result = subprocess.run([exe, '-m', f'etl.{module}', '--database', database],
                            cwd=ROOT, capture_output=True, text=True, timeout=900, env=env)
    return result


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--database', default='etl')
    parser.add_argument('--fail-after', type=int, default=None,
                        help='inject a mid-transaction crash starting at this 1-based task index')
    args = parser.parse_args()
    orchestrator_id = str(uuid4())
    started = datetime.now(timezone.utc)
    print(json.dumps(dict(sequence='amazon_movies_enrichment', database=args.database,
                          orchestrator_run_id=orchestrator_id, started_at=started.isoformat())))
    failed = None
    for index, (label, module) in enumerate(SEQUENCE, 1):
        result = run_one(module, args.database, orchestrator_id, args.fail_after, index)
        injected = 'injected failure' in (result.stderr or '')
        if args.fail_after is not None and index >= args.fail_after and module in WRITING_MODULES:
            ok = not result.returncode and injected  # the drill expects a clean injected crash
        else:
            ok = result.returncode == 0
        print(('PASS' if ok else 'FAIL'), f'{index}/{len(SEQUENCE)}', label,
              ('(injected crash, rollback expected)' if injected else ''),
              (result.stderr.strip().splitlines()[-1] if result.returncode and not injected else ''))
        if not ok:
            failed = (index, label)
            break
    finished = datetime.now(timezone.utc)
    summary = dict(database=args.database, orchestrator_run_id=orchestrator_id,
                   status='failed_at_%s_%s' % failed if failed else 'success',
                   started_at=started.isoformat(), finished_at=finished.isoformat())
    print(json.dumps(summary))
    return 0 if not failed else 1


if __name__ == '__main__':
    sys.exit(main())
