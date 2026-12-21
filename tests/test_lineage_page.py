from pathlib import Path

from etl.lineage_report import build_payload, lineage_path, lineage_slug
from etl.page_evidence import PAGE_SQL, is_amazon, normalize
from warehouse.snapshot import ddl_text

ROOT = Path(__file__).resolve().parents[1]


def edition(movie_id, title, status, product_id, pages=0, distinct=0):
    return dict(movie_id=movie_id, canonical_title=title, status=status, product_id=product_id,
                relation_type='edition_of', confidence='0.97', rule_version='amazon-catalog-imdb-v1',
                media_format='DVD', classification='movie', title_raw=title, crawl_status='pending',
                page_links=pages, distinct_pages=distinct)


def test_normalize_strips_query_fragment_and_trailing_slash():
    assert normalize('https://www.amazon.com/dp/B00003CXI0?tag=x#reviews') == 'https://www.amazon.com/dp/B00003CXI0'
    assert normalize('https://www.amazon.com/dp/B00003CXI0/') == 'https://www.amazon.com/dp/B00003CXI0'
    assert normalize('http://www.amazon.com/gp/product/B00003CXI0') == 'http://www.amazon.com/gp/product/B00003CXI0'


def test_amazon_domain_is_explicit():
    assert is_amazon('https://www.amazon.com/dp/B00003CXI0')
    assert is_amazon('http://www.amazon.com/dp/B00003CXI0')
    assert not is_amazon('https://www.amazon.co.uk/dp/B00003CXI0')
    assert not is_amazon('https://smile.amazon.com/dp/B00003CXI0')


def test_page_sql_is_deduplicated_and_covers_three_sources():
    text = PAGE_SQL.upper()
    assert 'SELECT DISTINCT PRODUCT_ID, PAGE_URL' in text
    assert 'CRAWL_MANIFEST' in text and 'REFERENCE_PRODUCT_PAGE' in text
    assert 'AMAZON_PRODUCT_PAGE_ARCHIVE' in text
    assert text.count("WWW.AMAZON.COM") >= 2


def test_snapshot_ddl_uses_shared_page_definition():
    text = ddl_text()
    assert '{{PAGE_EVIDENCE}}' not in text
    assert PAGE_SQL.strip() in text
    assert (ROOT / 'sql/warehouse_snapshot.sql').read_text(encoding='utf-8').count('{{PAGE_EVIDENCE}}') == 1


def test_lineage_slug_handles_chinese_titles():
    assert lineage_slug('Harry Potter') == 'harry-potter'
    assert lineage_slug('哈利波特') == ''
    first = lineage_path('哈利波特').name
    second = lineage_path('指环王').name
    assert first != second
    assert first.startswith('movie-lineage-') and first.endswith('.json')
    assert '哈利波特' not in first
    assert lineage_path('Harry Potter').name.startswith('movie-lineage-harry-potter-')


def test_build_payload_splits_status_and_keeps_empty_merges():
    editions = [
        edition('m1', 'Harry Potter and the Sorcerer Stone', 'active', 'B00003CXI0', pages=2, distinct=2),
        edition('m1', 'Harry Potter and the Sorcerer Stone', 'active', 'B00003CXI1', pages=1, distinct=1),
        edition('m2', 'Harry Potter Boxset', 'needs_review', 'B000062TU1'),
    ]
    totals = [dict(movie_id='m1', page_links=3, distinct_pages=2),
              dict(movie_id='m2', page_links=0, distinct_pages=0)]
    payload = build_payload('Harry Potter', editions, totals, [], global_totals=dict(page_links=3, distinct_pages=2))
    assert payload['merge_decisions'] == []
    summary = payload['summary']
    assert summary['active_movies'] == 1 and summary['needs_review_movies'] == 1
    assert summary['active_products'] == 2 and summary['needs_review_products'] == 1
    assert summary['merged_movies'] == 0
    assert summary['page_links'] == 3 and summary['distinct_pages'] == 2
    assert summary['sum_movie_distinct_pages'] == 2
    active = next(movie for movie in payload['movies'] if movie['status'] == 'active')
    assert active['edition_count'] == 2
    assert [item['distinct_pages'] for item in active['editions']] == [2, 1]


def test_movie_pages_are_not_summed_from_editions():
    """两个 ASIN 指向同一 URL 时，作品级去重网页数只算 1。"""
    editions = [edition('m1', 'Duplicate Pages', 'active', 'A1', pages=1, distinct=1),
                edition('m1', 'Duplicate Pages', 'active', 'A2', pages=1, distinct=1)]
    totals = [dict(movie_id='m1', page_links=2, distinct_pages=1)]
    movie = build_payload('Duplicate', editions, totals, [],
                          global_totals=dict(page_links=2, distinct_pages=1))['movies'][0]
    assert movie['page_links'] == 2
    assert movie['distinct_pages'] == 1


def test_cross_movie_same_url_is_deduplicated_globally():
    """两个不同作品引用同一 URL：关联 2、作品级去重之和 2、全局去重 1。"""
    editions = [edition('m1', 'Same URL Part One', 'active', 'A1', pages=1, distinct=1),
                edition('m2', 'Same URL Part Two', 'active', 'A2', pages=1, distinct=1)]
    totals = [dict(movie_id='m1', page_links=1, distinct_pages=1),
              dict(movie_id='m2', page_links=1, distinct_pages=1)]
    summary = build_payload('Same URL', editions, totals, [],
                            global_totals=dict(page_links=2, distinct_pages=1))['summary']
    assert summary['page_links'] == 2
    assert summary['sum_movie_distinct_pages'] == 2
    assert summary['distinct_pages'] == 1


def test_merged_movie_is_counted_separately():
    editions = [edition('m1', 'X', 'active', 'A1'), edition('m2', 'X', 'merged', 'A2'),
                edition('m3', 'X', 'needs_review', 'A3')]
    summary = build_payload('X', editions, [], [])['summary']
    assert summary['active_movies'] == 1
    assert summary['merged_movies'] == 1
    assert summary['needs_review_movies'] == 1
    assert summary['merged_products'] == 1


def test_build_payload_tolerates_movie_without_editions():
    payload = build_payload('Empty', [edition('m1', 'Empty', 'active', None)], [], [
        dict(decision='merge', confidence=0.97, rule_version='amazon-catalog-imdb-v1')])
    assert payload['movies'][0]['edition_count'] == 0
    assert payload['movies'][0]['distinct_pages'] == 0
    assert len(payload['merge_decisions']) == 1