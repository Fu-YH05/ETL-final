"""Read-only, general-purpose lineage lookups for the provenance page.

This module deliberately does not write report files.  It can be called from
the dashboard API for any title, ASIN, movie id, page URL or review id.
"""
import json

from psycopg import connect
from psycopg.rows import dict_row

from etl.local_db import dsn
from etl.lineage_report import (
    EDITION_LINEAGE, MERGE_LINEAGE,
    QUERY2, build_payload, rows,
)
from etl.page_evidence import PAGE_SQL, normalize


def _page_sql():
    return PAGE_SQL.replace('%', '%%')


def _scope_page_stats(conn, scope, values):
    if not values:
        return dict(page_links=0, distinct_pages=0)
    if scope == 'movie':
        query = f'''WITH evidence AS ({_page_sql()}), scoped AS (
            SELECT evidence.product_id, evidence.page_url
            FROM evidence JOIN public.product_movie pm ON pm.product_id = evidence.product_id
            WHERE pm.movie_id = ANY(%s::uuid[])
        )
        SELECT count(*)::bigint AS page_links, count(DISTINCT page_url)::bigint AS distinct_pages
        FROM scoped'''
    elif scope == 'product':
        query = f'''WITH evidence AS ({_page_sql()})
        SELECT count(*)::bigint AS page_links, count(DISTINCT page_url)::bigint AS distinct_pages
        FROM evidence WHERE product_id = ANY(%s::text[])'''
    elif scope == 'page':
        query = f'''WITH evidence AS ({_page_sql()})
        SELECT count(*)::bigint AS page_links, count(DISTINCT page_url)::bigint AS distinct_pages
        FROM evidence WHERE page_url = ANY(%s::text[])'''
    else:
        raise ValueError(scope)
    return dict(conn.execute(query, (values,)).fetchone())


MOVIE_EDITIONS = '''WITH evidence AS ({PAGE_SQL}), pages AS (
    SELECT evidence.product_id, evidence.page_url, pm.movie_id
    FROM evidence JOIN public.product_movie pm ON pm.product_id = evidence.product_id
)
SELECT m.movie_id, m.canonical_title, m.status,
       pm.product_id, pm.relation_type, pm.confidence, pm.rule_version,
       pe.media_format, pe.classification, pe.title_raw, cm.status AS crawl_status,
       count(pages.page_url) AS page_links, count(DISTINCT pages.page_url) AS distinct_pages
FROM movie m
LEFT JOIN product_movie pm ON pm.movie_id = m.movie_id
LEFT JOIN product_edition pe ON pe.product_id = pm.product_id
LEFT JOIN crawl_manifest cm ON cm.asin = pm.product_id
LEFT JOIN pages ON pages.movie_id = m.movie_id AND pages.product_id = pm.product_id
WHERE m.movie_id::text = %s
GROUP BY m.movie_id, m.canonical_title, m.status, pm.product_id, pm.relation_type,
         pm.confidence, pm.rule_version, pe.media_format, pe.classification, pe.title_raw, cm.status
ORDER BY pm.product_id'''

MERGE_BY_MOVIE = '''SELECT md.decision, md.confidence, md.rule_version, md.decided_at,
       md.entity_a::text AS entity_a, md.entity_b::text AS entity_b,
       ma.canonical_title AS title_a, ma.status AS status_a,
       mb.canonical_title AS title_b, mb.status AS status_b,
       md.evidence->>'asin' AS asin, md.evidence->>'shared_imdb_tconsts' AS shared_imdb_tconsts
FROM merge_decision md
LEFT JOIN movie ma ON ma.movie_id = md.entity_a
LEFT JOIN movie mb ON mb.movie_id = md.entity_b
WHERE md.entity_type = 'movie'
  AND (md.entity_a::text = %s OR md.entity_b::text = %s OR md.evidence->>'asin' = %s)
ORDER BY md.decided_at'''


def _movie_bundle(conn, snapshot, movie_id):
    movie = conn.execute(
        'SELECT movie_id::text AS movie_id, canonical_title AS title, status FROM movie WHERE movie_id::text=%s',
        (movie_id,)).fetchone()
    if not movie:
        return None
    editions = rows(conn, MOVIE_EDITIONS.format(PAGE_SQL=_page_sql()), (movie_id,))
    editions = [dict(row) for row in editions]
    merges = [dict(row) for row in rows(conn, MERGE_BY_MOVIE, (movie_id, movie_id, movie_id))]
    stats = _scope_page_stats(conn, 'movie', [movie_id])
    credits = [dict(row) for row in conn.execute(f'''
        SELECT person_name, role
        FROM wh_{snapshot}.credit WHERE movie_id=%s
        ORDER BY CASE role WHEN 'director' THEN 1 WHEN 'starring' THEN 2 ELSE 3 END,
                 person_name
        LIMIT 30
    ''', (movie_id,)).fetchall()]
    genres = [row['genre'] for row in conn.execute(
        f'SELECT genre FROM wh_{snapshot}.genre WHERE movie_id=%s ORDER BY genre',
        (movie_id,)).fetchall()]
    return dict(
        movie_id=str(movie['movie_id']), title=movie['title'], status=movie['status'],
        editions=editions, edition_count=len([e for e in editions if e.get('product_id')]),
        page_links=stats['page_links'], distinct_pages=stats['distinct_pages'],
        merge_decisions=merges, credits=credits, genres=genres,
    )


def _title_lineage(conn, title):
    pattern = f'%{title}%'
    page_sql = _page_sql()
    editions = rows(conn, EDITION_LINEAGE.format(PAGE_SQL=page_sql), (pattern,))
    # Keep the ASIN-to-URL evidence and derive both scopes from the same read.
    links = set()
    by_movie = {}
    for row in editions:
        pairs = {(row['product_id'], url) for url in row['page_urls'] or ()}
        by_movie.setdefault(row['movie_id'], set()).update(pairs)
        links.update(pairs)

    def counts(pairs):
        return dict(page_links=len(pairs), distinct_pages=len({url for _, url in pairs}))

    totals = [dict(movie_id=key, **counts(pairs)) for key, pairs in by_movie.items()]
    global_totals = counts(links)
    merges = rows(conn, MERGE_LINEAGE, (pattern, pattern))
    payload = build_payload(title, editions, totals, merges, global_totals=global_totals)
    payload['pages'] = [dict(product_id=asin, page_url=url) for asin, url in sorted(links)]
    return payload


def _asin_lineage(conn, snapshot, asin):
    products = [dict(row) for row in rows(conn, QUERY2, (asin,))]
    pages = [dict(row) for row in rows(
        conn, f'WITH evidence AS ({_page_sql()}) SELECT product_id, page_url FROM evidence WHERE product_id=%s ORDER BY page_url',
        (asin,))]
    counts = conn.execute('''
        SELECT count(*)::bigint AS raw_reviews,
               count(*) FILTER (WHERE cardinality(validation_errors)=0)::bigint AS valid_reviews
        FROM raw_review WHERE asin=%s
    ''', (asin,)).fetchone()
    movie_ids = []
    for product in products:
        if product.get('movie_id') and str(product['movie_id']) not in movie_ids:
            movie_ids.append(str(product['movie_id']))
    movies = []
    for movie_id in movie_ids:
        bundle = _movie_bundle(conn, snapshot, movie_id)
        if bundle:
            movies.append(bundle)
    merges = []
    seen = set()
    for movie in movies:
        for decision in movie.get('merge_decisions', []):
            key = json.dumps(decision, sort_keys=True, default=str)
            if key not in seen:
                seen.add(key)
                merges.append(decision)
    movie_stats = _scope_page_stats(conn, 'movie', movie_ids)
    product_stats = _scope_page_stats(conn, 'product', [asin])
    return dict(products=products, pages=pages, movies=movies, merge_decisions=merges,
                review_counts=dict(counts),
                page_stats=dict(query=product_stats, movie=movie_stats))


def _page_lineage(conn, snapshot, url):
    normalized = normalize(url.strip())
    matches = [dict(row) for row in rows(
        conn, f'WITH evidence AS ({_page_sql()}) SELECT product_id, page_url FROM evidence WHERE page_url=%s ORDER BY product_id',
        (normalized,))]
    products = []
    for match in matches:
        products.append(_asin_lineage(conn, snapshot, match['product_id']))
    movie_ids = sorted({m['movie_id'] for item in products for m in item['movies']})
    return dict(normalized_url=normalized, matches=matches, products=products,
                page_stats=dict(query=_scope_page_stats(conn, 'page', [normalized]),
                                movie=_scope_page_stats(conn, 'movie', movie_ids)))


def _movie_lineage(conn, snapshot, movie_id):
    bundle = _movie_bundle(conn, snapshot, movie_id)
    stats = _scope_page_stats(conn, 'movie', [movie_id]) if bundle else dict(page_links=0, distinct_pages=0)
    return dict(movies=[bundle] if bundle else [],
                merge_decisions=bundle.get('merge_decisions', []) if bundle else [],
                page_stats=dict(query=stats, movie=stats))


def _review_lineage(conn, snapshot, review_id):
    review = conn.execute(f'''
        SELECT review_id, movie_id, product_id, source_file_id, record_no,
               reviewer_id, profile_name, helpful_votes, total_votes,
               score_tenths, review_time_unix, summary, review_text,
               body_sentiment
        FROM wh_{snapshot}.review WHERE review_id=%s
    ''', (review_id,)).fetchone()
    if not review:
        return dict(review=None, raw_record=None, products=[], movies=[], merge_decisions=[],
                    page_stats=dict(query=dict(page_links=0, distinct_pages=0),
                                    movie=dict(page_links=0, distinct_pages=0)))
    raw = conn.execute('''
        SELECT r.source_file_id, r.record_no, r.asin, r.reviewer_id, r.profile_name,
               r.helpful_votes, r.total_votes, r.score, r.review_time_unix,
               r.summary, left(r.review_text, 1000) AS review_text,
               r.validation_errors, r.raw_sha256, r.text_norm_hash,
               rm.logical_review_id, rm.is_primary, rm.reason
        FROM raw_review r
        LEFT JOIN review_mapping rm USING (source_file_id, record_no)
        WHERE r.source_file_id=%s AND r.record_no=%s
    ''', (review['source_file_id'], review['record_no'])).fetchone()
    asin = raw['asin'] if raw else review['product_id']
    asin_bundle = _asin_lineage(conn, snapshot, asin)
    return dict(review=dict(review), raw_record=dict(raw) if raw else None,
                products=asin_bundle['products'], movies=asin_bundle['movies'],
                pages=asin_bundle['pages'], merge_decisions=asin_bundle['merge_decisions'],
                review_counts=asin_bundle['review_counts'], page_stats=asin_bundle['page_stats'])


def _summary(movies, page_stats, merges, extra=None):
    active = [m for m in movies if m.get('status') == 'active']
    merged = [m for m in movies if m.get('status') == 'merged']
    needs = [m for m in movies if m.get('status') == 'needs_review']
    counts = _product_counts(movies)
    result = dict(
        active_movies=len(active), merged_movies=len(merged), needs_review_movies=len(needs),
        movie_entities=len(movies),
        editions=counts['all_products'],
        active_products=counts['active_products'],
        confirmed_products=counts['confirmed_products'],
        pending_active_products=counts['pending_active_products'],
        needs_review_products=counts['needs_review_products'],
        merged_products=counts['merged_products'],
        movie_page_links=int(page_stats['movie']['page_links']),
        movie_distinct_pages=int(page_stats['movie']['distinct_pages']),
        query_page_links=int(page_stats['query']['page_links']),
        query_distinct_pages=int(page_stats['query']['distinct_pages']),
        merge_decisions=len(merges),
    )
    if extra:
        result.update(extra)
    return result


def _product_counts(movies):
    all_products = set()
    confirmed = set()
    pending_active = set()
    needs_review = set()
    merged = set()
    for movie in movies:
        status = movie.get('status')
        for edition in movie.get('editions') or []:
            product_id = edition.get('product_id')
            if not product_id:
                continue
            all_products.add(product_id)
            classification = edition.get('classification')
            relation_type = edition.get('relation_type')
            if status == 'active' and classification == 'movie' and relation_type == 'edition_of':
                confirmed.add(product_id)
            elif status == 'active' and classification == 'pending' and relation_type == 'edition_of':
                pending_active.add(product_id)
            elif status == 'needs_review':
                needs_review.add(product_id)
            elif status == 'merged' and classification == 'movie':
                merged.add(product_id)
    return dict(all_products=len(all_products),
                active_products=len(confirmed),
                confirmed_products=len(confirmed),
                pending_active_products=len(pending_active),
                needs_review_products=len(needs_review),
                merged_products=len(merged))


def _dedupe_page_entities(movies, products, pages, merges):
    movies_by_id = {}
    for movie in movies:
        movies_by_id.setdefault(movie.get('movie_id'), movie)
    products_by_id = {}
    for product in products:
        products_by_id.setdefault(product.get('product_id'), product)
    pages_by_url = {}
    for page in pages:
        pages_by_url.setdefault(page.get('page_url'), page)
    merges_by_key = {}
    for merge in merges:
        key = merge.get('decision_id') or json.dumps(merge, sort_keys=True, default=str)
        merges_by_key.setdefault(key, merge)
    return list(movies_by_id.values()), list(products_by_id.values()), \
        list(pages_by_url.values()), list(merges_by_key.values())


def _attach_title_sources(conn, result):
    editions = [e for movie in result['movies'] for e in movie['editions'] if e.get('product_id')]
    ids = sorted({e['product_id'] for e in editions})
    sources = {}
    if ids:
        records = rows(conn, """
            SELECT DISTINCT a.entity_id AS product_id, s.source_record_id, s.source_type,
                   s.locator->>'line_no' AS line_no
            FROM field_assertion a JOIN source_record s USING (source_record_id)
            WHERE a.entity_type='product' AND a.field_name='title'
              AND a.entity_id = ANY(%s::text[])
            ORDER BY 1, 2
        """, (ids,))
        for record in records:
            sources.setdefault(record['product_id'], []).append(record)
    for edition in editions:
        edition['title_sources'] = sources.get(edition['product_id'], [])
    result['summary']['products_with_title_source'] = len(sources)


def search(kind, value, database='etl', snapshot='bulk_release_v3'):
    kind = (kind or '').strip().lower()
    value = (value or '').strip()
    if kind not in ('title', 'asin', 'movie_id', 'page_url', 'review_id'):
        raise ValueError('查询类型须为 title / asin / movie_id / page_url / review_id')
    if not value:
        raise ValueError('请输入查询值')
    with connect(dsn(database), autocommit=True, row_factory=dict_row) as conn:
        if kind == 'title':
            payload = _title_lineage(conn, value)
            movies = payload.get('movies', [])
            merge_decisions = payload.get('merge_decisions', [])
            summary = dict(payload.get('summary', {}))
            counts = _product_counts(movies)
            summary.update(
                movie_entities=summary.get('active_movies', 0) + summary.get('needs_review_movies', 0) + summary.get('merged_movies', 0),
                editions=counts['all_products'],
                active_products=counts['active_products'],
                confirmed_products=counts['confirmed_products'],
                pending_active_products=counts['pending_active_products'],
                needs_review_products=counts['needs_review_products'],
                merged_products=counts['merged_products'],
                movie_page_links=summary.get('page_links', 0),
                movie_distinct_pages=summary.get('distinct_pages', 0),
                query_page_links=summary.get('page_links', 0),
                query_distinct_pages=summary.get('distinct_pages', 0),
                merge_decisions=len(merge_decisions),
            )
            result = dict(kind=kind, value=value, title=value, movies=movies,
                          merge_decisions=merge_decisions, products=[], pages=payload['pages'],
                          summary=summary)
        elif kind == 'asin':
            payload = _asin_lineage(conn, snapshot, value)
            movies = payload['movies']
            result = dict(kind=kind, value=value, title=movies[0]['title'] if movies else value,
                          movies=movies, merge_decisions=payload['merge_decisions'],
                          products=payload['products'], pages=payload['pages'],
                          review_counts=payload['review_counts'],
                          summary=_summary(movies, payload['page_stats'], payload['merge_decisions']))
        elif kind == 'page_url':
            payload = _page_lineage(conn, snapshot, value)
            movies, products, pages, merges = [], [], [], []
            for item in payload['products']:
                movies.extend(item['movies'])
                products.extend(item['products'])
                pages.extend(item['pages'])
                merges.extend(item['merge_decisions'])
            movies, products, pages, merges = _dedupe_page_entities(movies, products, pages, merges)
            result = dict(kind=kind, value=value, title=movies[0]['title'] if movies else value,
                          normalized_url=payload['normalized_url'], matches=payload['matches'],
                          movies=movies, merge_decisions=merges, products=products, pages=pages,
                          summary=_summary(movies, payload['page_stats'], merges))
        elif kind == 'movie_id':
            payload = _movie_lineage(conn, snapshot, value)
            movies = payload['movies']
            result = dict(kind=kind, value=value, title=movies[0]['title'] if movies else value,
                          movies=movies, merge_decisions=payload['merge_decisions'],
                          products=[], pages=[],
                          summary=_summary(movies, payload['page_stats'], payload['merge_decisions']))
        else:
            payload = _review_lineage(conn, snapshot, value)
            movies = payload['movies']
            result = dict(kind=kind, value=value, title=movies[0]['title'] if movies else value,
                          movies=movies, merge_decisions=payload['merge_decisions'],
                          products=payload['products'], pages=payload.get('pages', []),
                          review=payload['review'], raw_record=payload['raw_record'],
                          review_counts=payload.get('review_counts'),
                          summary=_summary(movies, payload['page_stats'], payload['merge_decisions']))
        _attach_title_sources(conn, result)
    return json.loads(json.dumps(result, ensure_ascii=False, default=str))
