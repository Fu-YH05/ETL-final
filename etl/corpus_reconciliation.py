"""Read-only reconciliation of the full compact review corpus."""
import json
import os

import psycopg

from .local_db import dsn


def run():
    expected = {
        'reviews': int(os.environ.get('ETL_EXPECTED_REVIEWS', '7911684')),
        'products': int(os.environ.get('ETL_EXPECTED_PRODUCTS', '253059')),
        'users': int(os.environ.get('ETL_EXPECTED_USERS', '889176')),
    }
    with psycopg.connect(dsn('etl'), autocommit=True) as conn:
        actual = {
            'reviews': conn.execute('SELECT count(*) FROM raw_review').fetchone()[0],
            'products': conn.execute('SELECT count(DISTINCT asin) FROM raw_review WHERE asin IS NOT NULL').fetchone()[0],
            'users': conn.execute("SELECT count(DISTINCT reviewer_id) FROM raw_review WHERE reviewer_id IS NOT NULL AND reviewer_id<>''").fetchone()[0],
            'quarantined': conn.execute('SELECT count(*) FROM raw_review WHERE cardinality(validation_errors)>0').fetchone()[0],
        }
    report = {'expected': expected, 'actual': actual,
              'differences': {key: actual[key] - value for key, value in expected.items()}}
    print(json.dumps(report, sort_keys=True))
    differences = {key: value for key, value in report['differences'].items() if value}
    if differences:
        raise SystemExit(f'full-corpus reconciliation failed: {differences}')


if __name__ == '__main__':
    run()
