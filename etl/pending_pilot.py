"""Pilot evidence bundle for high-review, no-title pending ASINs.

The pilot selects the highest-review pending ASINs that have no candidate
title in the UCSD 2014/2018 catalogs.  It writes review-text samples and can
probe the Wayback Machine for archived Amazon product pages.  It does not
modify any classification or warehouse table.
"""
import argparse
import csv
from datetime import datetime, timezone
import json
from pathlib import Path
import time
from urllib.request import Request, urlopen

from psycopg import connect
from psycopg.rows import dict_row

from etl.local_db import dsn

ROOT = Path(__file__).resolve().parents[1]
TITLES = ROOT / 'data/reports/bulk/titles.json'


def load_titles(path=TITLES):
    return json.loads(Path(path).read_text(encoding='utf-8')) if Path(path).exists() else {}


def wayback_lookup(asin, timeout=10):
    url = (
        'https://web.archive.org/cdx/search/cdx?url=amazon.com/dp/'
        f'{asin}&output=json&filter=statuscode:200&limit=1'
        '&fl=timestamp,original,statuscode,mimetype'
    )
    request = Request(url, headers={'User-Agent': 'CourseETL/1.0 (academic data integration)'})
    with urlopen(request, timeout=timeout) as response:
        rows = json.loads(response.read().decode('utf-8'))
    if len(rows) <= 1:
        return dict(status='no_snapshot')
    _, timestamp, original, status, mimetype = rows[1]
    return dict(status='available', timestamp=timestamp, original=original,
                http_status=status, mimetype=mimetype,
                archive_url=f'https://web.archive.org/web/{timestamp}/{original}')


def review_samples(conn, asin, limit=3):
    rows = conn.execute('''
        SELECT record_no, reviewer_id, profile_name, score, helpful_votes, total_votes,
               review_time_unix, summary, left(review_text, 800) AS review_text
        FROM raw_review
        WHERE asin=%s AND cardinality(validation_errors)=0
        ORDER BY helpful_votes DESC NULLS LAST, review_time_unix DESC NULLS LAST, record_no
        LIMIT %s
    ''', (asin, limit)).fetchall()
    return [dict(row) for row in rows]


def select(conn, titles, limit):
    rows = conn.execute('''
        SELECT pe.product_id, pe.title_raw, pe.media_format,
               coalesce(cm.status, 'not_crawled') AS crawl_status,
               count(r.record_no)::bigint AS raw_reviews,
               count(r.record_no) FILTER (WHERE cardinality(r.validation_errors)=0)::bigint AS valid_reviews
        FROM product_edition pe
        LEFT JOIN crawl_manifest cm ON cm.asin=pe.product_id
        LEFT JOIN raw_review r ON r.asin=pe.product_id::char(10)
        WHERE pe.classification='pending'
          AND coalesce(pe.classification_evidence->>'basis','')='untitled_not_inspected'
        GROUP BY pe.product_id, pe.title_raw, pe.media_format, cm.status
        ORDER BY raw_reviews DESC, pe.product_id
    ''').fetchall()
    selected = []
    for row in rows:
        if row['product_id'] in titles:
            continue
        selected.append(dict(row))
        if len(selected) >= limit:
            break
    return selected


def run(database='etl', limit=100, samples=3, output='data/reports/pending-pilot/top100.csv',
        summary_path='data/reports/pending-pilot/summary.json', wayback=False,
        wayback_timeout=10, wayback_delay=0.5):
    titles = load_titles()
    with connect(dsn(database), autocommit=True, row_factory=dict_row) as conn:
        selected = select(conn, titles, limit)
        rows = []
        wayback_error = None
        counts = dict(available=0, no_snapshot=0, network_error=0, not_requested=0, skipped=0)
        for rank, product in enumerate(selected, start=1):
            asin = product['product_id']
            reviews = review_samples(conn, asin, samples)
            wayback_info = dict(status='not_requested')
            if wayback:
                if wayback_error:
                    wayback_info = dict(status='skipped', error=wayback_error)
                else:
                    try:
                        wayback_info = wayback_lookup(asin, wayback_timeout)
                        time.sleep(wayback_delay)
                    except Exception as exc:
                        wayback_error = f'{type(exc).__name__}: {str(exc)[:200]}'
                        wayback_info = dict(status='network_error', error=wayback_error)
            counts[wayback_info['status']] = counts.get(wayback_info['status'], 0) + 1
            record = dict(rank=rank, asin=asin, raw_reviews=product['raw_reviews'],
                          valid_reviews=product['valid_reviews'], title_raw=product['title_raw'],
                          media_format=product['media_format'], crawl_status=product['crawl_status'],
                          wayback_status=wayback_info.get('status'),
                          wayback_timestamp=wayback_info.get('timestamp'),
                          wayback_url=wayback_info.get('archive_url'),
                          wayback_error=wayback_info.get('error'))
            for index in range(1, samples + 1):
                review = reviews[index - 1] if index <= len(reviews) else {}
                record[f'review_{index}_summary'] = review.get('summary', '')
                record[f'review_{index}_text'] = review.get('review_text', '')
                record[f'review_{index}_score'] = review.get('score', '')
            rows.append(record)
    target = Path(output)
    target.parent.mkdir(parents=True, exist_ok=True)
    fields = list(rows[0].keys()) if rows else ['rank', 'asin', 'raw_reviews', 'valid_reviews']
    with target.open('w', encoding='utf-8-sig', newline='') as handle:
        writer = csv.DictWriter(handle, fieldnames=fields)
        writer.writeheader()
        writer.writerows(rows)
    fingerprints = [
        tuple(row.get(f'review_{index}_text', '') for index in range(1, samples + 1))
        for row in rows
    ]
    summary = dict(
        generated_at=datetime.now(timezone.utc).isoformat(),
        selection='pending + untitled_not_inspected + no candidate title in UCSD 2014/2018',
        requested=limit, selected=len(selected),
        total_raw_reviews=sum(row['raw_reviews'] for row in rows),
        total_valid_reviews=sum(row['valid_reviews'] for row in rows),
        wayback=counts, wayback_error=wayback_error,
        samples_per_asin=samples,
        unique_review_sample_combinations=len(set(fingerprints)),
        top20_unique_review_sample_combinations=len(set(fingerprints[:20])),
        sample_independence_note='三条评论正文组合相同的 ASIN 不是独立样本；15/20 不是独立准确率估计',
        output=str(target),
        note='Wayback CDX only checks availability; archived page title parsing is a separate step.',
    )
    Path(summary_path).parent.mkdir(parents=True, exist_ok=True)
    Path(summary_path).write_text(json.dumps(summary, ensure_ascii=False, indent=2) + '\n', encoding='utf-8')
    return summary


def main(argv=None):
    parser = argparse.ArgumentParser(description='高评论量无标题待确认 ASIN 试点')
    parser.add_argument('--database', default='etl')
    parser.add_argument('--limit', type=int, default=100)
    parser.add_argument('--samples', type=int, default=3)
    parser.add_argument('--output', default='data/reports/pending-pilot/top100.csv')
    parser.add_argument('--summary', default='data/reports/pending-pilot/summary.json')
    parser.add_argument('--wayback', action='store_true')
    parser.add_argument('--wayback-timeout', type=int, default=10)
    parser.add_argument('--wayback-delay', type=float, default=0.5)
    args = parser.parse_args(argv)
    summary = run(args.database, args.limit, args.samples, args.output, args.summary,
                  args.wayback, args.wayback_timeout, args.wayback_delay)
    print(json.dumps(summary, ensure_ascii=False, indent=2))
    return 0


if __name__ == '__main__':
    raise SystemExit(main())
