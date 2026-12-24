from contextlib import closing
import json
import os
from pathlib import Path
from threading import Thread
from urllib.request import Request, urlopen
from uuid import uuid4

import pytest
from psycopg import connect, sql

from etl.local_db import dsn
from etl.migrate import migrate
from warehouse.benchmark import Benchmark
from warehouse.queries import QUERIES, parameters, statement
from warehouse.report import render
from warehouse.snapshot import build, export, read_exchange, schema_name


def test_schema_and_query_parameters():
    assert schema_name('term_01') == 'wh_term_01'
    with pytest.raises(ValueError):
        schema_name('../escape')
    with pytest.raises(ValueError):
        parameters('publication', {'weekday': '8'})
    with pytest.raises(ValueError):
        parameters('release_year', {'unknown': 'anything'})
    assert parameters('series_pages', {})['title'] == ''
    assert parameters('publication', {'weekday': ''})['weekday'] is None


def test_pair_variant_and_report():
    pair = statement('popular_cast', 'postgres', 'optimized', {'size': 2})
    triple = statement('popular_cast', 'postgres', 'optimized', {'size': 3})
    assert 'CAST(NULL AS TEXT) AS person_c' in pair
    assert 'person_c' in triple and 'LEFT JOIN actors c' in triple
    text = render(dict(snapshot='fixture', engines=['postgres'], cases=[dict(
        id='ratings', query='ratings', parameters={}, repeats=1, consistent=True, complete=True,
        results=[dict(engine='postgres', profile='baseline', median_ms=10.0, row_count=1),
                 dict(engine='postgres', profile='optimized', median_ms=2.0, row_count=1)])]))
    assert '5.00×' in text and 'ratings' in text
    assert '单引擎基线/优化结果一致' in text


@pytest.fixture
def pg_warehouse(tmp_path):
    if not os.getenv('WAREHOUSE_TEST_POSTGRES'):
        pytest.skip('Set WAREHOUSE_TEST_POSTGRES=1 and configure ETL_DSN to run the warehouse integration test')
    name = f'wh_test_{uuid4().hex}'
    root = Path(__file__).resolve().parents[1]
    with connect(dsn('postgres'), autocommit=True) as admin:
        admin.execute(sql.SQL('CREATE DATABASE {}').format(sql.Identifier(name)))
        try:
            with connect(dsn(name)) as conn:
                conn.execute((root / 'sql/compact_schema.sql').read_text(encoding='utf-8'))
            migrate(name)
            with connect(dsn(name)) as conn:
                conn.execute((root / 'tests/fixtures/warehouse.sql').read_text(encoding='utf-8'))
            metadata = build(name, name)
            assert metadata['counts'] == dict(movie=3, edition=7, page=2, credit=9, genre=4,
                                             review=3, movie_stats=3, classification=5)
            assert metadata['quality']['invalid_review_scores'] == 0
            assert metadata['quality']['pages_outside_amazon'] == 0
            path = export(name, name, tmp_path)
            assert read_exchange(tmp_path, name)[1]['token'] == metadata['token']
            yield name, path, metadata
        finally:
            admin.execute(sql.SQL('DROP DATABASE {}').format(sql.Identifier(name)))


def test_warehouse_sql_and_optional_replica_parity(pg_warehouse, tmp_path):
    from warehouse.backends import neo_driver, spark_session
    from warehouse.publish import publish_graph, publish_spark

    name, path, metadata = pg_warehouse
    parquet = str(tmp_path / 'parquet')
    engines = ['postgres']
    with closing(Benchmark(name, name, parquet)) as runner:
        if os.getenv('WAREHOUSE_TEST_SPARK'):
            runner.spark = spark_session()
            publish_spark(runner.spark, path.as_uri(), parquet, metadata)
            engines.append('spark')
        if os.getenv('WAREHOUSE_TEST_NEO4J'):
            runner.driver = neo_driver()
            publish_graph(runner.driver, path, metadata)
            engines.append('neo4j')
        # 上映时间查询需要 bulk_release_v3 才有的三张表，不在本 fixture 快照内。
        cases = [(query_id, {'title': 'Harry Potter'} if query_id.startswith('series_') else {})
                 for query_id in QUERIES
                 if not QUERIES[query_id].title.startswith('时间 · ')]
        cases += [('publication', {'year': 2002, 'month': 5, 'quarter': 2, 'weekday': 2}),
                  ('publication', {'year': 2002, 'month': 5}), ('ratings', {'minimum': 45}),
                  ('popular_cast', {'genre': 'Adventure', 'size': 3}), ('credits', {'actor': 'Alex'}),
                  ('combined', {'year': 2001, 'genre': 'Adventure', 'director': 'Dana', 'actor': 'Blair'}),
                  ('combined', {'genre': 'Unknown'}), ('versions', {'title': "' OR TRUE --"})]
        rows_for = {}
        for query_id, fields in cases:
            result = runner.run(query_id, fields, repeats=1, engines=engines)
            assert result['complete'] and result['consistent'], (query_id, fields, result)
            rows_for[query_id, tuple(fields.items())] = result['results'][0]['rows']
        if len(engines) == 3:
            from warehouse.dashboard import Dashboard

            with Dashboard(0, runner) as dashboard:
                thread = Thread(target=dashboard.serve_forever, daemon=True)
                thread.start()
                try:
                    base = f'http://127.0.0.1:{dashboard.server_port}'
                    with urlopen(f'{base}/', timeout=30) as response:
                        assert b'id="chart"' in response.read()
                    with urlopen(f'{base}/api/catalog', timeout=30) as response:
                        assert len(json.load(response)['queries']) == len(QUERIES)
                    request = Request(f'{base}/api/run', data=b'{"query":"ratings","parameters":{},"repeats":1}',
                                      headers={'Content-Type': 'application/json'})
                    with urlopen(request, timeout=90) as response:
                        benchmark = json.load(response)
                    assert benchmark['complete'] and benchmark['consistent']
                    assert len(benchmark['results']) == 6
                    assert all(row['median_ms'] > 0 for row in benchmark['results'])
                finally:
                    dashboard.shutdown()
                    thread.join()
    assert rows_for['publication', (('year', 2002), ('month', 5), ('quarter', 2), ('weekday', 2))] == [
        dict(edition_count=1, movie_count=1)]
    assert rows_for['publication', (('year', 2002), ('month', 5))] == [dict(edition_count=2, movie_count=1)]
    assert rows_for['ratings', ()][0]['avg_score_hundredths'] == 450
    assert rows_for['ratings', ()][0]['review_count'] == 2
    assert rows_for['ratings', ()][1]['avg_score_hundredths'] == 300
    exactly_four_and_a_half = rows_for['ratings', (('minimum', 45),)]
    assert len(exactly_four_and_a_half) == 1
    assert exactly_four_and_a_half[0]['avg_score_hundredths'] == 450
    assert rows_for['us_release_calendar', ()] == [dict(movie_count=1)]
    assert rows_for['review_activity', ()] == [
        dict(activity_year=2002, activity_month=8, review_count=3, movie_count=2)]
    assert rows_for['positive_body', ()][0]['body_positive_count'] == 1
    assert rows_for['positive_body', ()][0]['body_scored_count'] == 2
    series_key = (('title', 'Harry Potter'),)
    assert rows_for['series_pages', series_key][0]['extra_pages'] == 1
    assert len(rows_for['series_pages', series_key]) == 2
    assert [row['evidence_url'] for row in rows_for['series_evidence_sources', series_key]] == ['https://example.com/fixture']
    assert rows_for['classification', ()][-2]['classification'] == 'series'
    assert sum(row['raw_review_count'] for row in rows_for['classification', ()]) == 8
    assert len(rows_for['credits', (('actor', 'Alex'),)]) == 2
    (triple,) = rows_for['popular_cast', (('genre', 'Adventure'), ('size', 3))]
    assert (triple['movie_count'], triple['review_count']) == (1, 2)
    assert len(rows_for['combined', (('year', 2001), ('genre', 'Adventure'), ('director', 'Dana'), ('actor', 'Blair'))]) == 1
    assert rows_for['combined', (('genre', 'Unknown'),)] == []
    assert rows_for['versions', (('title', "' OR TRUE --"),)] == []


def test_series_pages_uses_null_without_page_evidence():
    query = QUERIES['series_pages']
    assert 'ELSE 0' not in query.sql
    assert 'THEN count(DISTINCT p.page_url) - 1 END' in query.sql
    assert 'ELSE null' in query.cypher


def test_release_year_returns_all_years():
    query = QUERIES['release_year']
    assert query.fields == ('year',)
    assert 'LIMIT' not in query.sql.upper()
    assert 'LIMIT' not in query.cypher.upper()


def test_ratings_includes_exact_average_boundary():
    assert 'score_sum >= %(minimum)s * s.scored_count' in statement(
        'ratings', 'postgres', 'optimized', {'minimum': 30, 'positive': 0, 'limit': 50})
    assert 'score_sum >= $minimum * scored_count' in statement(
        'ratings', 'neo4j', 'optimized', {'minimum': 30, 'positive': 0, 'limit': 50})
