"""Read-only coverage and data-quality summaries for the governance page.

The page is intentionally separate from the 31-case three-engine benchmark:
it explains what is in the warehouse and what is still pending, without
changing the performance/acceptance workload.
"""
from datetime import datetime, timezone
import json
from pathlib import Path
import time

from psycopg import connect
from psycopg.rows import dict_row

from etl.local_db import dsn
from etl.quality_gate import checks as quality_checks

ROOT = Path(__file__).resolve().parents[1]
TITLES_PATH = ROOT / 'data/reports/bulk/titles.json'
_CACHE = {}
_CACHE_TTL = 1800


def _cache_path(database, snapshot):
    safe = f'{database}-{snapshot}'.replace('/', '_').replace('\\', '_')
    return ROOT / 'data/reports' / f'coverage-{safe}.json'


def _quality_gate_path(database, snapshot):
    safe = f'{database}-{snapshot}'.replace('/', '_').replace('\\', '_')
    return ROOT / 'data/reports' / f'quality-gate-{safe}.json'


def _cache_matches(meta, database, snapshot, token, titles_mtime_ns):
    return (
        meta.get('database') == database
        and meta.get('snapshot') == snapshot
        and meta.get('token') == token
        and meta.get('titles_mtime_ns') == titles_mtime_ns
    )


def refresh_quality_gate(database='etl', snapshot='bulk_release_v3'):
    """Run the read-only quality checks once and store the result for the page."""
    started = time.time()
    with connect(dsn(database), autocommit=True) as qconn:
        checks = quality_checks(qconn)
        token = qconn.execute(
            f"SELECT document->>'token' FROM wh_{snapshot}.snapshot_manifest"
        ).fetchone()[0]
    result = dict(
        source='live_read_only', database=database, snapshot=snapshot, token=token,
        checked_at=datetime.now(timezone.utc).isoformat(),
        duration_ms=round((time.time() - started) * 1000),
        total=len(checks),
        passed=sum(1 for _, ok, _ in checks if ok),
        failed=sum(1 for _, ok, _ in checks if not ok),
        checks=[dict(name=name, ok=bool(ok), detail=detail) for name, ok, detail in checks],
    )
    path = _quality_gate_path(database, snapshot)
    result['persisted'] = True
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(json.dumps(result, ensure_ascii=False, indent=2) + '\n', encoding='utf-8')
    except OSError as exc:
        result['persisted'] = False
        result['write_error'] = f'{type(exc).__name__}: {str(exc)[:200]}'
    return result


def quality_gate_summary(database='etl', snapshot='bulk_release_v3', token=None):
    path = _quality_gate_path(database, snapshot)
    if not path.exists():
        return dict(source='not_run', total=0, passed=0, failed=0, checks=[],
                    message='尚未运行质量检查；请执行 python -m warehouse.coverage --refresh-quality')
    result = json.loads(path.read_text(encoding='utf-8'))
    if result.get('database') != database or result.get('snapshot') != snapshot:
        return dict(source='not_run', total=0, passed=0, failed=0, checks=[],
                    message='质量检查结果与当前数据库/快照不匹配')
    if not token or result.get('token') != token:
        result = dict(result, source='stale', stale=True,
                      message='快照 token 缺失或不一致，质量检查结果无法验证')
    return result


def _load_titles():
    path = TITLES_PATH
    if not path.exists():
        return None
    key = ('titles', str(path), path.stat().st_mtime_ns)
    if key not in _CACHE:
        _CACHE[key] = json.loads(path.read_text(encoding='utf-8'))
    return _CACHE[key]


def _num(value):
    if value is None:
        return None
    return int(value) if isinstance(value, (int, float)) else value


def _rows(conn, query, params=()):
    return [dict(row) for row in conn.execute(query, params).fetchall()]


def _classification(conn, snapshot):
    base = _rows(conn, f'''
        SELECT classification, product_count, raw_review_count
        FROM wh_{snapshot}.classification ORDER BY classification
    ''')
    invalid = {row['classification']: row['count'] for row in _rows(conn, '''
        SELECT pe.classification, count(*)::bigint AS count
        FROM raw_review r JOIN product_edition pe ON r.asin = pe.product_id::char(10)
        WHERE cardinality(r.validation_errors) > 0
        GROUP BY pe.classification
    ''')}
    return [dict(classification=row['classification'], products=row['product_count'],
                 raw_reviews=row['raw_review_count'],
                 valid_reviews=row['raw_review_count'] - invalid.get(row['classification'], 0))
            for row in base]


def _pending_rows(conn):
    return _rows(conn, '''
        SELECT pe.product_id,
               coalesce(pe.classification_evidence->>'basis', '(none)') AS basis,
               count(r.record_no)::bigint AS raw_reviews,
               count(r.record_no) FILTER (WHERE cardinality(r.validation_errors) = 0)::bigint AS valid_reviews
        FROM product_edition pe
        LEFT JOIN raw_review r ON r.asin = pe.product_id::char(10)
        WHERE pe.classification = 'pending'
        GROUP BY pe.product_id, pe.classification_evidence->>'basis'
    ''')


def _pending_layers(rows, titles):
    layers = {
        'named': {'layer': 'named', 'products': 0, 'raw_reviews': 0, 'valid_reviews': 0},
        'unique_candidate': {'layer': 'unique_candidate', 'products': 0, 'raw_reviews': 0, 'valid_reviews': 0},
        'conflict_candidate': {'layer': 'conflict_candidate', 'products': 0, 'raw_reviews': 0, 'valid_reviews': 0},
        'no_candidate': {'layer': 'no_candidate', 'products': 0, 'raw_reviews': 0, 'valid_reviews': 0},
    }
    for row in rows:
        if row['basis'] != 'untitled_not_inspected':
            layer = 'named'
        else:
            entries = titles.get(row['product_id'], [])
            keys = {entry.get('key') for entry in entries}
            layer = 'no_candidate' if not keys else ('unique_candidate' if len(keys) == 1 else 'conflict_candidate')
        target = layers[layer]
        target['products'] += 1
        target['raw_reviews'] += row['raw_reviews']
        target['valid_reviews'] += row['valid_reviews']
    return list(layers.values())


def _top_pending(rows, titles, limits=(100, 1000, 5000, 10000)):
    rows = sorted(rows, key=lambda row: (-row['raw_reviews'], row['product_id']))
    result = []
    for limit in limits:
        subset = rows[:limit]
        with_title = [row for row in subset if row['product_id'] in titles]
        result.append(dict(
            limit=limit,
            products=len(subset),
            raw_reviews=sum(row['raw_reviews'] for row in subset),
            valid_reviews=sum(row['valid_reviews'] for row in subset),
            with_title_products=len(with_title),
            with_title_raw_reviews=sum(row['raw_reviews'] for row in with_title),
            with_title_valid_reviews=sum(row['valid_reviews'] for row in with_title),
            no_title_products=len(subset) - len(with_title),
            no_title_raw_reviews=sum(row['raw_reviews'] for row in subset) - sum(row['raw_reviews'] for row in with_title),
            no_title_valid_reviews=sum(row['valid_reviews'] for row in subset) - sum(row['valid_reviews'] for row in with_title),
        ))
    return result


def _optional_v4(conn):
    exists = conn.execute(
        "SELECT to_regclass('v4_candidate.product_classification') IS NOT NULL AS exists"
    ).fetchone()['exists']
    if not exists:
        return None
    rows = _rows(conn, '''
        SELECT classification, entity_match_status, tier,
               count(*)::bigint AS products,
               coalesce(sum(valid_reviews), 0)::bigint AS valid_reviews
        FROM v4_candidate.product_classification
        GROUP BY classification, entity_match_status, tier
        ORDER BY classification, entity_match_status, tier
    ''')
    totals = _rows(conn, '''
        SELECT count(*)::bigint AS products,
               coalesce(sum(valid_reviews), 0)::bigint AS valid_reviews,
               count(*) FILTER (WHERE classification='movie')::bigint AS movie_class_products,
               count(*) FILTER (WHERE entity_match_status='high_confidence')::bigint AS high_confidence_products,
               coalesce(sum(valid_reviews) FILTER (WHERE entity_match_status='high_confidence'), 0)::bigint AS high_confidence_valid_reviews,
               count(*) FILTER (WHERE entity_match_status='candidate')::bigint AS candidate_products,
               coalesce(sum(valid_reviews) FILTER (WHERE entity_match_status='candidate'), 0)::bigint AS candidate_valid_reviews,
               count(*) FILTER (WHERE entity_match_status='ambiguous')::bigint AS ambiguous_products,
               coalesce(sum(valid_reviews) FILTER (WHERE entity_match_status='ambiguous'), 0)::bigint AS ambiguous_valid_reviews,
               count(*) FILTER (WHERE entity_match_status='unresolved')::bigint AS unresolved_products,
               coalesce(sum(valid_reviews) FILTER (WHERE entity_match_status='unresolved'), 0)::bigint AS unresolved_valid_reviews
        FROM v4_candidate.product_classification
    ''')[0]
    return dict(totals=totals, rows=rows)


def summary(database='etl', snapshot='bulk_release_v3', refresh=False):
    key = (database, snapshot)
    now = time.time()
    titles_mtime_ns = TITLES_PATH.stat().st_mtime_ns if TITLES_PATH.exists() else None
    cache_path = _cache_path(database, snapshot)
    titles = _load_titles()
    titles_available = titles is not None
    titles = titles or {}
    with connect(dsn(database), autocommit=True, row_factory=dict_row) as conn:
        manifest = conn.execute(
            f'SELECT document FROM wh_{snapshot}.snapshot_manifest').fetchone()['document']
        token = manifest.get('token')
        if not refresh and key in _CACHE and now - _CACHE[key][0] < _CACHE_TTL:
            cached = _CACHE[key][1]
            if _cache_matches(cached.get('cache', {}), database, snapshot, token, titles_mtime_ns):
                cached['quality_gate'] = quality_gate_summary(database, snapshot, token)
                return cached
        if not refresh and cache_path.exists() and now - cache_path.stat().st_mtime < _CACHE_TTL:
            cached = json.loads(cache_path.read_text(encoding='utf-8'))
            if _cache_matches(cached.get('cache', {}), database, snapshot, token, titles_mtime_ns):
                _CACHE[key] = (now, cached)
                cached['quality_gate'] = quality_gate_summary(database, snapshot, token)
                return cached
        classification = _classification(conn, snapshot)
        pending_rows = _pending_rows(conn)
        pending_layers = _pending_layers(pending_rows, titles)
        top_pending = _top_pending(pending_rows, titles)
        counts = manifest.get('counts', {})
        quality = manifest.get('quality', {})
        crawl = {row['status']: row['count'] for row in _rows(conn, '''
            SELECT coalesce(status, '(null)') AS status, count(*)::bigint AS count
            FROM crawl_manifest GROUP BY 1 ORDER BY 1
        ''')}
        quality_gate = quality_gate_summary(database, snapshot, token)
        v4 = _optional_v4(conn)
    total_products = sum(row['products'] for row in classification)
    total_raw = sum(row['raw_reviews'] for row in classification)
    total_valid = sum(row['valid_reviews'] for row in classification)
    movie = next((row for row in classification if row['classification'] == 'movie'), {})
    pending = next((row for row in classification if row['classification'] == 'pending'), {})
    for row in top_pending:
        row['raw_share'] = round(row['raw_reviews'] / pending.get('raw_reviews', 1) * 100, 2)
        row['valid_share'] = round(row['valid_reviews'] / pending.get('valid_reviews', 1) * 100, 2)
        row['with_title_share'] = round(row['with_title_raw_reviews'] / row['raw_reviews'] * 100, 2) if row['raw_reviews'] else 0
    if not titles_available:
        for row in top_pending:
            for field in ('with_title_products', 'with_title_raw_reviews', 'with_title_valid_reviews',
                          'no_title_products', 'no_title_raw_reviews', 'no_title_valid_reviews',
                          'with_title_share'):
                row[field] = None
        for row in pending_layers:
            if row['layer'] in ('unique_candidate', 'conflict_candidate', 'no_candidate'):
                row['products'] = row['raw_reviews'] = row['valid_reviews'] = None
    result = dict(
        generated_at=datetime.now(timezone.utc).isoformat(),
        snapshot=dict(name=snapshot, token=manifest.get('token'), version=manifest.get('version'),
                      counts=counts, quality=quality),
        totals=dict(
            products=total_products, raw_reviews=total_raw, valid_reviews=total_valid,
            movie_products=movie.get('products', 0), movie_raw_reviews=movie.get('raw_reviews', 0),
            movie_valid_reviews=movie.get('valid_reviews', 0),
            pending_products=pending.get('products', 0), pending_raw_reviews=pending.get('raw_reviews', 0),
            pending_valid_reviews=pending.get('valid_reviews', 0),
            movie_product_share=round(movie.get('products', 0) / total_products * 100, 2) if total_products else 0,
            movie_valid_review_share=round(movie.get('valid_reviews', 0) / total_valid * 100, 2) if total_valid else 0,
            pending_product_share=round(pending.get('products', 0) / total_products * 100, 2) if total_products else 0,
            pending_valid_review_share=round(pending.get('valid_reviews', 0) / total_valid * 100, 2) if total_valid else 0,
        ),
        classification=classification,
        pending_layers=pending_layers,
        top_pending=top_pending,
        sources=dict(catalog_titles=len(titles), catalog_titles_available=titles_available, crawl_manifest=crawl,
                     snapshot_rows=counts, snapshot_quality=quality),
        v4_candidate=v4,
        quality_gate=quality_gate,
        notes=[
            '覆盖率与 31/31 一致性验收是两个不同指标；31/31 只证明三引擎结果一致。',
            'pending 是未知，不是已确认的非电影；待确认中的电影占比需抽样估计。',
            'top-N 按待确认 ASIN 的原始评论量排序；with_title 表示在 UCSD 2014/2018 候选标题中存在标题。',
            'quality_gate 是最近一次存储的只读检查结果；需要重新检查时执行 python -m warehouse.coverage --refresh-quality。',
            *([] if titles_available else ['外部目录 titles.json 未加载，标题覆盖率和无标题分层暂不可用。']),
        ],
    )
    result['cache'] = dict(database=database, snapshot=snapshot, token=manifest.get('token'),
                           titles_mtime_ns=titles_mtime_ns)
    result = json.loads(json.dumps(result, ensure_ascii=False, default=str))
    result['cache']['persisted'] = True
    try:
        cache_path.parent.mkdir(parents=True, exist_ok=True)
        cache_path.write_text(json.dumps(result, ensure_ascii=False, indent=2) + '\n', encoding='utf-8')
    except OSError as exc:
        result['cache']['persisted'] = False
        result['cache']['write_error'] = f'{type(exc).__name__}: {str(exc)[:200]}'
    _CACHE[key] = (now, result)
    return result


if __name__ == '__main__':
    import argparse
    parser = argparse.ArgumentParser(description='覆盖率缓存与质量门刷新')
    parser.add_argument('--database', default='etl')
    parser.add_argument('--snapshot', default='bulk_release_v3')
    parser.add_argument('--refresh-quality', action='store_true', help='运行17项只读质量检查并存储结果')
    parser.add_argument('--refresh-coverage', action='store_true', help='重算覆盖率缓存')
    args = parser.parse_args()
    if not args.refresh_quality and not args.refresh_coverage:
        parser.print_help()
    if args.refresh_quality:
        result = refresh_quality_gate(args.database, args.snapshot)
        print(json.dumps({k: result[k] for k in ('source', 'passed', 'total', 'failed', 'duration_ms', 'persisted')},
                         ensure_ascii=False))
    if args.refresh_coverage:
        result = summary(args.database, args.snapshot, refresh=True)
        print(json.dumps({k: result['totals'][k] for k in ('products', 'pending_products')},
                         ensure_ascii=False))
