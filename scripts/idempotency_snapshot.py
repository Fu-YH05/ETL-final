"""Business-state fingerprint for a true same-database replay comparison.

Run IDs, timestamps and other audit-only columns are intentionally excluded.
The fingerprint uses row count plus the sum of PostgreSQL 64-bit text hashes,
so it is order-independent and fast enough for the 7.9M review tables.
"""
import argparse
from datetime import datetime, timezone
import json
from pathlib import Path
import sys

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from psycopg import connect

from etl.local_db import dsn

TABLES = {
    'product_edition': [
        'product_id', 'title_raw', 'classification', 'classification_evidence',
        'media_format', 'languages', 'subtitles', 'region_code', 'cut_name',
        'publisher', 'product_release_date', 'product_release_precision', 'missing_reason',
    ],
    'product_movie': [
        'product_id', 'movie_id', 'relation_type', 'confidence', 'evidence', 'rule_version',
    ],
    'movie': ['movie_id', 'canonical_title', 'status'],
    'external_work_candidate': [
        'product_id', 'external_source', 'external_id', 'source_record_id', 'work_type',
        'primary_title', 'original_title', 'start_year', 'genres', 'score',
        'decision_status', 'evidence', 'rule_version',
    ],
    'merge_decision': [
        'decision_id', 'entity_type', 'entity_a', 'entity_b', 'decision',
        'confidence', 'evidence', 'rule_version',
    ],
    'raw_review': [
        'source_file_id', 'record_no', 'line_start', 'line_end', 'asin',
        'raw_sha256', 'text_norm_hash', 'validation_errors',
    ],
    'review_mapping': [
        'logical_review_id', 'source_file_id', 'record_no', 'is_primary',
        'reason', 'rule_version', 'confidence',
    ],
}

WHERE = {
    'merge_mapping_active': ('merge_mapping', 'WHERE active',
                             ['entity_type', 'from_entity', 'to_entity', 'decision_id',
                              'kind', 'rule_version']),
    'field_selection_current': ('field_selection', 'WHERE valid_to IS NULL',
                                ['entity_type', 'entity_id', 'field_name', 'final_value',
                                 'rationale', 'rule_version']),
}


def _fingerprint(conn, table, columns, where=''):
    expression = "concat_ws('|', " + ", ".join(
        f"coalesce({column}::text, '')" for column in columns) + ")"
    row = conn.execute(f'''
        SELECT count(*)::bigint AS count,
               coalesce(sum(hashtextextended({expression}, 0)), 0)::text AS hash_sum
        FROM {table} {where}
    ''').fetchone()
    return dict(count=row[0], hash_sum=row[1])


def snapshot(database='etl_airflow_replay'):
    with connect(dsn(database, allow_override=False), autocommit=True) as conn:
        tables = {}
        for name, columns in TABLES.items():
            tables[name] = _fingerprint(conn, name, columns)
        for name, (table, where, columns) in WHERE.items():
            tables[name] = _fingerprint(conn, table, columns, where)
        audit = {}
        audit['field_assertion'] = _fingerprint(conn, 'field_assertion', [
            'entity_type', 'entity_id', 'field_name', 'member_key', 'raw_value',
            'normalized_value', 'source_record_id', 'source_review_record_no',
            'rule_version', 'confidence', 'quality_status',
        ])
        audit['merge_mapping_all_count'] = dict(
            count=conn.execute('SELECT count(*)::bigint FROM merge_mapping').fetchone()[0])
        audit['field_selection_all_count'] = dict(
            count=conn.execute('SELECT count(*)::bigint FROM field_selection').fetchone()[0])
        audit['etl_run_count'] = dict(
            count=conn.execute('SELECT count(*)::bigint FROM etl_run').fetchone()[0])
    return dict(
        database=database, captured_at=datetime.now(timezone.utc).isoformat(),
        tables=tables, audit=audit,
    )


def compare(before, after):
    differences = []
    for name in sorted(set(before['tables']) | set(after['tables'])):
        if before['tables'].get(name) != after['tables'].get(name):
            differences.append(dict(
                table=name, before=before['tables'].get(name),
                after=after['tables'].get(name),
            ))
    return dict(identical=not differences, differences=differences)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--database', default='etl_airflow_replay')
    parser.add_argument('--baseline', type=Path)
    parser.add_argument('--output', type=Path, required=True)
    args = parser.parse_args()
    current = snapshot(args.database)
    args.output.parent.mkdir(parents=True, exist_ok=True)
    args.output.write_text(json.dumps(current, ensure_ascii=False, indent=2) + '\n', encoding='utf-8')
    print(json.dumps({name: value['count'] for name, value in current['tables'].items()},
                     ensure_ascii=False))
    if args.baseline:
        before = json.loads(args.baseline.read_text(encoding='utf-8'))
        comparison = compare(before, current)
        comparison_path = args.output.with_suffix('.compare.json')
        comparison_path.write_text(json.dumps(comparison, ensure_ascii=False, indent=2) + '\n',
                                   encoding='utf-8')
        print(json.dumps(comparison, ensure_ascii=False, indent=2))


if __name__ == '__main__':
    main()
