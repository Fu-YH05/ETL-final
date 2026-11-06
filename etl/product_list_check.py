"""Verify complete ASIN coverage and mutually exclusive collection states."""
import json
import os
import psycopg

from .local_db import dsn


def run():
    expected = int(os.environ.get('ETL_EXPECTED_PRODUCTS', '253059'))
    with psycopg.connect(dsn('etl'), autocommit=True) as conn:
        product_count = conn.execute('SELECT count(*) FROM product_edition').fetchone()[0]
        manifest_count = conn.execute('SELECT count(*) FROM crawl_manifest').fetchone()[0]
        missing_manifest = conn.execute('''SELECT count(*) FROM product_edition p
            LEFT JOIN crawl_manifest c ON c.asin=p.product_id WHERE c.asin IS NULL''').fetchone()[0]
        orphan_manifest = conn.execute('''SELECT count(*) FROM crawl_manifest c
            LEFT JOIN product_edition p ON p.product_id=c.asin WHERE p.product_id IS NULL''').fetchone()[0]
        fetching = conn.execute("SELECT count(*) FROM crawl_manifest WHERE status='fetching'").fetchone()[0]
        status_rows = conn.execute('SELECT status,count(*) FROM crawl_manifest GROUP BY status ORDER BY status').fetchall()
    statuses = {name: count for name, count in status_rows}
    report = dict(expected_products=expected, products=product_count, manifest=manifest_count,
                  missing_manifest=missing_manifest, orphan_manifest=orphan_manifest,
                  in_progress_fetching=fetching, statuses=statuses,
                  status_total=sum(statuses.values()))
    print(json.dumps(report, ensure_ascii=False, sort_keys=True))
    problems = []
    if product_count != expected:
        problems.append(f'product count {product_count} != {expected}')
    if manifest_count != expected or report['status_total'] != expected:
        problems.append('manifest/status totals do not equal complete ASIN count')
    if missing_manifest or orphan_manifest:
        problems.append('product and crawl manifest are not one-to-one')
    if fetching:
        problems.append('interrupted fetching rows must be recovered before acceptance')
    if problems:
        raise SystemExit('; '.join(problems))


if __name__ == '__main__':
    run()
