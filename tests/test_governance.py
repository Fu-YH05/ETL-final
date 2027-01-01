import pytest
import json
from pathlib import Path
from psycopg import connect

from etl.local_db import dsn
from warehouse import coverage, lineage


def _require_database():
    try:
        connect(dsn('etl', allow_override=False), connect_timeout=5).close()
    except Exception:
        pytest.skip('本地 etl 数据库不可用')


def _require_replay():
    try:
        connect(dsn('etl_airflow_replay', allow_override=False), connect_timeout=5).close()
    except Exception:
        pytest.skip('本地 etl_airflow_replay 数据库不可用')


def test_coverage_summary_explains_the_pending_gap():
    _require_database()
    summary = coverage.summary()
    assert summary['totals']['products'] == 253059
    assert summary['totals']['pending_products'] == 232336
    assert summary['totals']['movie_products'] == 16433
    assert [row['limit'] for row in summary['top_pending']] == [100, 1000, 5000, 10000]
    assert summary['top_pending'][0]['with_title_products'] <= summary['top_pending'][0]['products']
    assert summary['pending_layers'][-1]['layer'] == 'no_candidate'
    assert summary['pending_layers'][-1]['products'] == 143264


def test_lineage_search_by_asin_and_movie_id():
    _require_database()
    asin = lineage.search('asin', 'B00003CXI0')
    assert asin['summary']['active_movies'] == 1
    assert asin['summary']['movie_entities'] == 1
    assert asin['summary']['editions'] == 3
    assert asin['summary']['movie_distinct_pages'] == 0
    assert asin['summary']['query_distinct_pages'] == 0
    movie = lineage.search('movie_id', '31ea72b5-9342-5d3e-81b2-9c1af8341153')
    assert movie['summary']['editions'] == 3
    assert movie['summary']['active_movies'] == 1
    assert movie['movies'][0]['genres']


def test_lineage_search_is_generic_for_any_title():
    _require_database()
    result = lineage.search('title', 'Letters From a Killer')
    assert result['summary']['active_movies'] == 1
    assert result['summary']['merged_movies'] == 2
    assert result['summary']['movie_entities'] == 3
    assert result['summary']['active_products'] == 2
    assert result['summary']['needs_review_products'] == 0
    assert result['summary']['editions'] == 2
    assert result['summary']['query_distinct_pages'] == 2
    assert result['summary']['movie_distinct_pages'] == 2
    assert len(result['merge_decisions']) == 3


def test_lineage_black_catalogue_sources_are_separate_from_page_evidence():
    _require_database()
    result = lineage.search('title', 'black')
    editions = [e for m in result['movies'] for e in m['editions']]
    assert result['summary']['products_with_title_source'] == 139
    assert result['summary']['query_distinct_pages'] == len({p['page_url'] for p in result['pages']}) == 2
    example = next(e for e in editions if e['product_id'] == 'B000056BRV')
    assert example['distinct_pages'] == 0
    assert example['title_sources'][0]['source_type'] == 'ucsd_amazon_2014_catalogue'
    assert example['title_sources'][0]['line_no'] == '40828'


def test_lineage_harry_potter_separates_confirmed_and_all_products():
    _require_database()
    result = lineage.search('title', 'Harry Potter')
    assert result['summary']['active_movies'] == 8
    assert result['summary']['active_products'] == 17
    assert result['summary']['confirmed_products'] == 17
    assert result['summary']['pending_active_products'] == 0
    assert result['summary']['needs_review_products'] == 10
    assert result['summary']['editions'] == 27


def test_product_counts_separate_pending_active_from_confirmed():
    movies = [
        dict(status='active', editions=[
            dict(product_id='A', classification='movie', relation_type='edition_of'),
            dict(product_id='B', classification='pending', relation_type='edition_of'),
        ]),
        dict(status='needs_review', editions=[
            dict(product_id='C', classification='pending', relation_type='edition_of'),
            dict(product_id='D', classification='movie', relation_type='edition_of'),
        ]),
        dict(status='merged', editions=[
            dict(product_id='E', classification='movie', relation_type='edition_of'),
        ]),
    ]
    counts = lineage._product_counts(movies)
    assert counts['confirmed_products'] == 1
    assert counts['pending_active_products'] == 1
    assert counts['needs_review_products'] == 2
    assert counts['merged_products'] == 1
    assert counts['all_products'] == 5


def test_page_entities_are_deduped_by_movie_product_page_and_decision():
    movies = [
        dict(movie_id='m1', title='Film', status='active', editions=[dict(product_id='A')]),
        dict(movie_id='m1', title='Film', status='active', editions=[dict(product_id='B')]),
    ]
    products = [dict(product_id='A'), dict(product_id='B'), dict(product_id='A')]
    pages = [
        dict(product_id='A', page_url='https://www.amazon.com/dp/A'),
        dict(product_id='B', page_url='https://www.amazon.com/dp/A'),
    ]
    merges = [dict(decision='merge', confidence=0.9), dict(decision='merge', confidence=0.9)]
    deduped_movies, deduped_products, deduped_pages, deduped_merges = \
        lineage._dedupe_page_entities(movies, products, pages, merges)
    assert len(deduped_movies) == 1
    assert len(deduped_products) == 2
    assert len(deduped_pages) == 1
    assert len(deduped_merges) == 1


def test_lineage_page_url_and_review_id_resolve():
    _require_database()
    page = lineage.search('page_url', 'https://www.amazon.com/dp/0005445825')
    assert page['summary']['query_distinct_pages'] == 1
    assert page['summary']['movie_distinct_pages'] == 1
    review = lineage.search('review_id', '00000609-3df8-07cc-334a-de0e903973aa')
    assert review['raw_record']['asin'] == 'B00005JM5B'
    assert review['summary']['movie_entities'] == 1


def test_coverage_v4_statuses_are_not_mislabeled_as_confirmed():
    _require_database()
    summary = coverage.summary()
    if not summary.get('v4_candidate'):
        pytest.skip('v4_candidate 尚未构建')
    totals = summary['v4_candidate']['totals']
    assert totals['products'] == 231823
    assert totals['high_confidence_products'] == 40
    assert totals['candidate_products'] == 9766
    assert totals['ambiguous_products'] == 5640
    assert totals['unresolved_products'] == 216377
    assert totals['high_confidence_products'] + totals['candidate_products'] == 9806
    assert 'confirmed' not in {row['entity_match_status'] for row in summary['v4_candidate']['rows']}


def test_coverage_quality_gate_is_live_and_passes():
    _require_database()
    gate = coverage.summary()['quality_gate']
    if gate['source'] == 'not_run':
        pytest.skip('质量门缓存尚未生成')
    assert gate['source'] == 'live_read_only'
    assert gate['failed'] == 0
    assert gate['passed'] == gate['total']
    assert gate['total'] >= 17
    assert gate.get('checked_at')


def test_coverage_cache_paths_are_isolated():
    assert coverage._cache_path('etl', 'bulk_release_v3') != coverage._cache_path('etl_airflow_replay', 'bulk_release_v3')
    assert coverage._cache_path('etl', 'bulk_release_v3') != coverage._cache_path('etl', 'bulk_release_v4')


def test_cache_metadata_requires_token_and_title_version():
    meta = dict(database='etl', snapshot='bulk_release_v3', token='token-1', titles_mtime_ns=123)
    assert coverage._cache_matches(meta, 'etl', 'bulk_release_v3', 'token-1', 123)
    assert not coverage._cache_matches(meta, 'etl', 'bulk_release_v3', 'token-2', 123)
    assert not coverage._cache_matches(meta, 'etl', 'bulk_release_v3', 'token-1', 124)


def test_quality_gate_cache_token_mismatch_marks_stale():
    _require_database()
    gate = coverage.quality_gate_summary(token='wrong-token')
    if gate['source'] == 'not_run':
        pytest.skip('质量门缓存尚未生成')
    assert gate['source'] == 'stale'
    assert coverage.quality_gate_summary(token=None)['source'] == 'stale'


def test_delivery_list_includes_replay_fix_files():
    text = Path('docs/交付清单.md').read_text(encoding='utf-8')
    for name in ('etl/merge_movies.py', 'etl/match_imdb_candidates.py',
                 'tests/test_acceptance.py', 'tests/test_merge_select.py'):
        assert name in text


def test_replay_valid_mappings_match_production():
    _require_database()
    _require_replay()
    sql = '''
        SELECT pm.product_id::text, pm.movie_id::text, pm.confidence::text,
               pm.rule_version, pm.evidence::text
        FROM product_movie pm
        JOIN movie m ON m.movie_id=pm.movie_id
        JOIN product_edition pe ON pe.product_id=pm.product_id
        WHERE m.status='active' AND pe.classification='movie'
    '''
    with connect(dsn('etl', allow_override=False), autocommit=True) as production, \
            connect(dsn('etl_airflow_replay', allow_override=False), autocommit=True) as replay:
        assert production.execute('SELECT current_database()').fetchone()[0] == 'etl'
        assert replay.execute('SELECT current_database()').fetchone()[0] == 'etl_airflow_replay'
        expected = set(production.execute(sql).fetchall())
        actual = set(replay.execute(sql).fetchall())
    assert len(expected) == 16433
    assert actual == expected
    production_by_asin = {row[0]: row for row in expected}
    replay_by_asin = {row[0]: row for row in actual}
    downgraded = [
        asin for asin, row in production_by_asin.items()
        if float(row[2]) >= 0.95 and (
            float(replay_by_asin[asin][2]) < float(row[2])
            or replay_by_asin[asin][3] != row[3]
            or replay_by_asin[asin][4] != row[4]
        )
    ]
    assert downgraded == []


def test_replay_three_real_asins_are_active_canonical():
    _require_database()
    _require_replay()
    expected = {
        'B00005JPS8': '53b9015c-2c3e-5ee2-a271-ace2d58da700',
        '079283965X': '57845577-14f7-5bbe-ae7c-c5a24ce4e1b5',
        '0792842731': '57845577-14f7-5bbe-ae7c-c5a24ce4e1b5',
    }
    for db in ('etl', 'etl_airflow_replay'):
        with connect(dsn(db, allow_override=False), autocommit=True) as conn:
            assert conn.execute('SELECT current_database()').fetchone()[0] == db
            for asin, movie_id in expected.items():
                row = conn.execute('''
                    SELECT pm.movie_id::text, m.status
                    FROM product_movie pm JOIN movie m ON m.movie_id=pm.movie_id
                    WHERE pm.product_id=%s
                ''', (asin,)).fetchone()
                assert row == (movie_id, 'active'), (db, asin, row)


def test_replay_confidence_regression_asins_keep_strong_evidence():
    _require_database()
    _require_replay()
    sql = '''
        SELECT pm.confidence::text, pm.rule_version, pm.evidence::text
        FROM product_movie pm JOIN movie m ON m.movie_id=pm.movie_id
        WHERE pm.product_id=%s AND m.status='active'
    '''
    with connect(dsn('etl', allow_override=False), autocommit=True) as production, \
            connect(dsn('etl_airflow_replay', allow_override=False), autocommit=True) as replay:
        for asin in ('B0006IIPIK', 'B00006ADEM', '0790731010'):
            assert production.execute(sql, (asin,)).fetchone() == replay.execute(sql, (asin,)).fetchone(), asin


def test_reconciliation_dsn_bypasses_task_database_override(monkeypatch):
    _require_database()
    monkeypatch.setenv('ETL_DATABASE_OVERRIDE', 'etl_airflow_replay')
    with connect(dsn('etl', allow_override=False), autocommit=True) as conn:
        assert conn.execute('SELECT current_database()').fetchone()[0] == 'etl'


def test_candidate_report_has_calculated_and_persisted_results():
    _require_database()
    path = Path('data/pilot/reference/imdb_candidate_report.json')
    if not path.exists():
        pytest.skip('候选报告尚未生成')
    report = json.loads(path.read_text(encoding='utf-8'))
    assert {'calculated_decisions', 'persisted_decisions',
            'calculated_status_counts', 'persisted_status_counts'} <= set(report)
    with connect(dsn('etl_airflow_replay', allow_override=False), autocommit=True) as conn:
        for asin in ('B0006IIPIK', 'B00006ADEM', '0790731010'):
            persisted = report['persisted_decisions'].get(asin)
            if persisted is None:
                continue
            row = conn.execute('''
                SELECT external_id, decision_status, score::text, rule_version
                FROM external_work_candidate
                WHERE product_id=%s AND external_source='imdb'
                ORDER BY score DESC, external_id LIMIT 1
            ''', (asin,)).fetchone()
            assert persisted['top'] == row[0]
            assert persisted['status'] == row[1]
            assert float(persisted['score']) == float(row[2])
            assert persisted['rule_version'] == row[3]


def test_lineage_search_rejects_unknown_kind():
    with pytest.raises(ValueError):
        lineage.search('unknown', 'x')
