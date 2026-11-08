"""Resilient report-file writes.

Windows antivirus/sync tools intermittently lock files right after creation
(PermissionError 13); report writes are audit output, not transactional data,
so retry briefly and degrade to a warning instead of failing the whole run.
"""
import sys
import time


def write_report(path, text, attempts=5, delay=1.0):
    last = None
    for attempt in range(1, attempts + 1):
        try:
            path.write_text(text, encoding='utf-8')
            return True
        except PermissionError as exc:
            last = exc
            if attempt < attempts:
                time.sleep(delay)
    print(f'WARNING: could not write report {path} after {attempts} attempts: {last}',
          file=sys.stderr)
    return False
