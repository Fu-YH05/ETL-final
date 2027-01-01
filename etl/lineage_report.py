"""Execute the four required lineage demonstrations on real entities."""
import hashlib
import json
import re
from datetime import datetime, timezone
from pathlib import Path

from .local_db import dsn
from .page_evidence import PAGE_SQL

ROOT = Path(__file__).resolve().parents[1]

QUERY1 = '''SELECT s.field_name, s.final_value, s.rationale, s.rule_version,
       m.disposition, m.reason, a.raw_value, a.normalized_value, a.confidence,
       a.quality_status, a.rule_version AS assertion_rule, a.source_record_id,
       sr.source_type, sr.locator, sr.raw_hash, sr.acquired_at, sr.snapshot_path,
       a.source_review_record_no
FROM field_selection s
JOIN field_selection_member m ON m.selection_id = s.selection_id
JOIN field_assertion a ON a.assertion_id = m.assertion_id
LEFT JOIN source_record sr ON sr.source_record_id = a.source_record_id
WHERE s.entity_type='movie' AND s.entity_id=%s AND s.field_name=%s AND s.valid_to IS NULL
ORDER BY m.disposition, a.assertion_id'''

QUERY2 = '''SELECT pe.product_id, pe.title_raw, pe.media_format, pe.product_release_date,
       pe.product_release_precision, pe.classification, pm.movie_id, mv.canonical_title,
       pm.relation_type, pm.confidence, pm.rule_version, cm.status AS crawl_status,
       cm.reason AS crawl_reason, c.external_id, c.score, c.decision_status
FROM product_edition pe
LEFT JOIN crawl_manifest cm ON cm.asin = pe.product_id
LEFT JOIN product_movie pm ON pm.product_id = pe.product_id
LEFT JOIN movie mv ON mv.movie_id = pm.movie_id
LEFT JOIN external_work_candidate c ON c.product_id = pe.product_id AND c.external_source='imdb'
   AND c.score = (SELECT max(c2.score) FROM external_work_candidate c2
                  WHERE c2.product_id = pe.product_id AND c2.external_source='imdb')
WHERE pe.product_id=%s'''

QUERY3 = '''SELECT a.entity_type, a.entity_id, a.field_name, s.field_name AS final_field,
       s.final_value, s.valid_from, s.valid_to, a.quality_status, a.rule_version,
       m.disposition, m.reason
FROM field_assertion a
LEFT JOIN field_selection_member m ON m.assertion_id = a.assertion_id
LEFT JOIN field_selection s ON s.selection_id = m.selection_id AND s.valid_to IS NULL
WHERE a.source_record_id=%s
ORDER BY a.entity_type, a.entity_id, a.field_name'''

QUERY4 = '''SELECT p.person_id, p.canonical_name, p.status, pa.raw_name, pa.normalized_candidate,
       pa.language_code, sr.source_type, sr.locator, md.decision, md.confidence,
       md.rule_version, md.decided_at, mp.movie_id, mv.canonical_title, mp.role,
       mp.raw_credit, mp.billing_order, mp.starring_basis
FROM person p
LEFT JOIN person_alias pa ON pa.person_id = p.person_id
LEFT JOIN source_record sr ON sr.source_record_id = pa.source_record_id
LEFT JOIN merge_decision md ON md.entity_type='person'
   AND (md.entity_a = p.person_id OR md.entity_b = p.person_id)
LEFT JOIN movie_person mp ON mp.person_id = p.person_id
LEFT JOIN movie mv ON mv.movie_id = mp.movie_id
WHERE p.person_id=%s
ORDER BY pa.alias_id, md.decided_at, mv.canonical_title'''

EDITION_LINEAGE = '''WITH evidence AS ({PAGE_SQL}), pages AS (
    SELECT evidence.product_id, evidence.page_url, pm.movie_id
    FROM evidence JOIN public.product_movie pm ON pm.product_id = evidence.product_id
)
SELECT m.movie_id, m.canonical_title, m.status,
       pm.product_id, pm.relation_type, pm.confidence, pm.rule_version,
       pe.media_format, pe.classification, pe.title_raw, cm.status AS crawl_status,
       count(pages.page_url) AS page_links, count(DISTINCT pages.page_url) AS distinct_pages,
       array_agg(DISTINCT pages.page_url) FILTER (WHERE pages.page_url IS NOT NULL) AS page_urls
FROM movie m
LEFT JOIN product_movie pm ON pm.movie_id = m.movie_id
LEFT JOIN product_edition pe ON pe.product_id = pm.product_id
LEFT JOIN crawl_manifest cm ON cm.asin = pm.product_id
LEFT JOIN pages ON pages.movie_id = m.movie_id AND pages.product_id = pm.product_id
WHERE m.canonical_title ILIKE %s
GROUP BY m.movie_id, m.canonical_title, m.status, pm.product_id, pm.relation_type,
         pm.confidence, pm.rule_version, pe.media_format, pe.classification, pe.title_raw, cm.status
ORDER BY m.canonical_title, pm.product_id'''

MOVIE_PAGE_TOTALS = '''WITH evidence AS ({PAGE_SQL}), pages AS (
    SELECT pm.movie_id, evidence.page_url
    FROM evidence JOIN public.product_movie pm ON pm.product_id = evidence.product_id
)
SELECT m.movie_id, count(pages.page_url) AS page_links, count(DISTINCT pages.page_url) AS distinct_pages
FROM movie m
LEFT JOIN pages ON pages.movie_id = m.movie_id
WHERE m.canonical_title ILIKE %s
GROUP BY m.movie_id'''

GLOBAL_PAGE_TOTAL = '''WITH evidence AS ({PAGE_SQL}), scoped AS (
    SELECT evidence.page_url
    FROM evidence
    JOIN public.product_movie pm ON pm.product_id = evidence.product_id
    JOIN movie m ON m.movie_id = pm.movie_id
    WHERE m.canonical_title ILIKE %s
)
SELECT count(*) AS page_links, count(DISTINCT page_url) AS distinct_pages FROM scoped'''

MERGE_LINEAGE = '''SELECT md.decision, md.confidence, md.rule_version, md.decided_at,
       md.entity_a::text AS entity_a, md.entity_b::text AS entity_b,
       ma.canonical_title AS title_a, ma.status AS status_a,
       mb.canonical_title AS title_b, mb.status AS status_b,
       md.evidence->>'asin' AS asin, md.evidence->>'shared_imdb_tconsts' AS shared_imdb_tconsts
FROM merge_decision md
LEFT JOIN movie ma ON ma.movie_id = md.entity_a
LEFT JOIN movie mb ON mb.movie_id = md.entity_b
WHERE md.entity_type = 'movie' AND (ma.canonical_title ILIKE %s OR mb.canonical_title ILIKE %s)
ORDER BY md.decided_at'''


def rows(conn, query, params):
    from psycopg.rows import dict_row
    return [dict(row) for row in conn.execute(query, params)]


def lineage_slug(title):
    """文件名片段：纯 ASCII 片名给可读片段，中文等片名留空，由调用方补哈希避免冲突。"""
    return re.sub(r'[^a-z0-9]+', '-', title.casefold()).strip('-')


def lineage_path(title, root=ROOT):
    slug = lineage_slug(title)
    digest = hashlib.sha1(title.encode('utf-8')).hexdigest()[:8]
    name = f'movie-lineage-{slug}-{digest}.json' if slug else f'movie-lineage-{digest}.json'
    return Path(root) / 'data/lineage' / name


def build_payload(title, editions, page_totals, merges, global_totals=None, generated_at=None):
    """整理作品级血缘包。

    `distinct_pages` 是对整个片名检索范围用 `COUNT(DISTINCT page_url)` 得到的全局去重数；
    `sum_movie_distinct_pages` 是各作品内部先去重、再相加的结果；`page_links` 是
    版本×网页的关联数。三者不可互相替代。
    """
    totals = {str(row['movie_id']): row for row in page_totals}
    movies = {}
    for row in editions:
        key = str(row['movie_id'])
        movie = movies.setdefault(key, dict(
            movie_id=key, title=row['canonical_title'], status=row['status'],
            editions=[], edition_count=0, page_links=0, distinct_pages=0))
        if not row['product_id']:
            continue
        movie['editions'].append(dict(
            product_id=row['product_id'], relation_type=row['relation_type'],
            confidence=row['confidence'], rule_version=row['rule_version'],
            media_format=row['media_format'], classification=row['classification'],
            title_raw=row['title_raw'], crawl_status=row['crawl_status'],
            page_links=int(row['page_links'] or 0), distinct_pages=int(row['distinct_pages'] or 0)))
    for movie in movies.values():
        total = totals.get(movie['movie_id'], {})
        movie['page_links'] = int(total.get('page_links') or 0)
        movie['distinct_pages'] = int(total.get('distinct_pages') or 0)
        movie['edition_count'] = len(movie['editions'])
    groups = {'active': ([], []), 'needs_review': ([], []), 'merged': ([], [])}
    for movie in movies.values():
        key = movie['status'] if movie['status'] in groups else 'other'
        groups.setdefault(key, ([], []))[0].append(movie)
        groups[key][1].append(movie['edition_count'])
    sum_movie_distinct = sum(movie['distinct_pages'] for movie in movies.values())
    global_totals = global_totals or {}
    summary = dict(page_links=int(global_totals.get('page_links') or 0) or
                                  sum(movie['page_links'] for movie in movies.values()),
                   sum_movie_distinct_pages=sum_movie_distinct,
                   distinct_pages=int(global_totals.get('distinct_pages')
                                      if global_totals.get('distinct_pages') is not None
                                      else sum_movie_distinct))
    for key, (members, counts) in groups.items():
        summary[f'{key}_movies'] = len(members)
        summary[f'{key}_products'] = sum(counts)
    return dict(
        generated_at=(generated_at or datetime.now(timezone.utc)).isoformat(), title=title,
        summary=summary,
        page_counting=dict(
            page_links='版本×网页的关联数',
            sum_movie_distinct_pages='各作品内部按规范化 URL 去重后相加，作品之间可能重复',
            distinct_pages='整个片名检索范围内按规范化 URL 全局去重的网页数，用 COUNT(DISTINCT page_url) 独立计算'),
        movies=sorted(movies.values(), key=lambda movie: (movie['status'] != 'active', movie['title'])),
        merge_decisions=merges)


def movie_lineage(title, database='etl'):
    """任意片名关键词：版本、网页证据与电影合并记录（通用血缘，不绑定具体系列）。"""
    import psycopg
    from psycopg.rows import dict_row
    pattern = f'%{title}%'
    # PG 客户端占位符用 %s，网页口径里的 LIKE '%' 必须先转义成 '%%'。
    page_sql = PAGE_SQL.replace('%', '%%')
    with psycopg.connect(dsn(database), autocommit=True, row_factory=dict_row) as conn:
        editions = rows(conn, EDITION_LINEAGE.format(PAGE_SQL=page_sql), (pattern,))
        totals = rows(conn, MOVIE_PAGE_TOTALS.format(PAGE_SQL=page_sql), (pattern,))
        global_totals = rows(conn, GLOBAL_PAGE_TOTAL.format(PAGE_SQL=page_sql), (pattern,))[0]
        merges = rows(conn, MERGE_LINEAGE, (pattern, pattern))
    payload = build_payload(title, editions, totals, merges, global_totals=global_totals)
    output = lineage_path(title)
    output.parent.mkdir(parents=True, exist_ok=True)
    from .report_io import write_report
    write_report(output, json.dumps(payload, ensure_ascii=False, indent=2, default=str))
    print(json.dumps(dict(path=str(output), **payload['summary'],
                          merge_decisions=len(merges)), ensure_ascii=False))
    return output, payload


def run(database='etl'):
    import psycopg
    from psycopg.rows import dict_row
    with psycopg.connect(dsn(database), autocommit=True, row_factory=dict_row) as conn:
        movie = conn.execute('''SELECT s.entity_id,s.field_name FROM field_selection s
            WHERE s.entity_type='movie' AND s.valid_to IS NULL AND s.final_value IS NOT NULL
            ORDER BY s.entity_id LIMIT 1''').fetchone()
        asin = conn.execute('''SELECT pe.product_id FROM product_edition pe
            WHERE pe.title_raw IS NOT NULL ORDER BY pe.product_id LIMIT 1''').fetchone()
        source = conn.execute("SELECT source_record_id FROM source_record "
                              "WHERE source_type='reference_product_page' ORDER BY source_record_id LIMIT 1").fetchone()
        person = conn.execute('''SELECT mp.person_id FROM movie_person mp ORDER BY mp.person_id LIMIT 1''').fetchone()
        demo = dict(generated_at=datetime.now(timezone.utc).isoformat(), examples={})
        if movie:
            demo['examples']['query1_movie_field'] = dict(
                movie_id=movie['entity_id'], field_name=movie['field_name'],
                rows=rows(conn, QUERY1, (movie['entity_id'], movie['field_name'])))
        if asin:
            demo['examples']['query2_asin'] = dict(asin=asin['product_id'],
                                                   rows=rows(conn, QUERY2, (asin['product_id'],)))
        if source:
            demo['examples']['query3_source_record'] = dict(
                source_record_id=str(source['source_record_id']),
                rows=rows(conn, QUERY3, (source['source_record_id'],)))
        if person:
            demo['examples']['query4_person'] = dict(person_id=str(person['person_id']),
                                                     rows=rows(conn, QUERY4, (person['person_id'],)))
    output = ROOT/'data/lineage/lineage_demo.json'
    output.parent.mkdir(parents=True, exist_ok=True)
    from .report_io import write_report
    write_report(output, json.dumps(demo, ensure_ascii=False, indent=2, default=str))
    print(json.dumps({key: len(value['rows']) for key, value in demo['examples'].items()}, ensure_ascii=False))


if __name__ == '__main__':
    import argparse
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--database', default='etl')
    parser.add_argument('--title', help='按片名关键词输出作品级血缘（版本、网页、合并记录）')
    args = parser.parse_args()
    if args.title:
        movie_lineage(args.title, args.database)
    else:
        run(args.database)