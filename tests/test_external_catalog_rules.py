import csv
import json
import os

import pytest

from experiments import external_catalog_coverage as probe
from experiments.external_catalog_selfcheck import dual_source_consistency, load_products


def test_parent_conflict_preserves_children_without_promoting_longest(monkeypatch, tmp_path):
    monkeypatch.setattr(probe, 'imdb_candidates', lambda *args: ({'alpha': ['a']}, {'a': work('a')}))
    children = [dict(asin='one', title='Alpha', source='fixture', line_no=1),
                dict(asin='two', title='Beta', source='fixture', line_no=2)]
    pop = {a: dict(valid_reviews=1, raw_reviews=1) for a in 'xyz'}
    rows, _ = probe.match_catalogs(pop, pop, {}, {'y': children[0]},
                                   {'x': children, 'y': children, 'z': [children[0]] * 2})
    probe.write_products(tmp_path, rows)
    x, y, z = load_products(tmp_path / 'new-title-products.csv')
    assert x['strict_status'] == x['status_2023'] == 'parent_title_conflict'
    assert not x['imdb_tconst'] and not x['unique_tconst_2023']
    assert json.loads(x['parent_conflict_records']) == children
    assert y['strict_status'] == z['strict_status'] == 'unique_movie'


@pytest.mark.skipif(not os.getenv('WAREHOUSE_TEST_POSTGRES'), reason='Requires PostgreSQL')
def test_sql_identity_on_temporary_rows():
    with probe.connect(probe.dsn('etl')) as conn:
        conn.execute("""CREATE TEMP TABLE raw_review AS
            SELECT 1 AS source_file_id, n AS record_no, 'x' AS asin, 'hash' AS text_norm_hash,
                   123 AS review_time_unix, score, reviewer_id, ARRAY[]::text[] AS validation_errors
            FROM (VALUES (1, 'user', 4), (2, 'user', 4.0), (3, 'user', 3),
                         (4, '', 4), (5, '', 4), (6, NULL, 4), (7, NULL, 4)) t(n, reviewer_id, score)""")
        conn.execute("CREATE TEMP TABLE product_edition AS SELECT 'x' AS product_id, 'movie' AS classification")
        metrics, _ = probe.review_metrics(conn, ['x'], {'x': 'unique_movie'})
        assert metrics['valid_reviews'] == 7
        assert metrics['movie_identities'] == metrics['unique_identities'] == 6
        assert metrics['new_vs_movie_pool'] == metrics['new_vs_classified_pool'] == 0


def work(tconst, kind='movie'):
    return dict(tconst=tconst, title='Alpha', year=2001, kind=kind)


@pytest.mark.parametrize('kind', ['tvMovie', 'video', 'short', 'tvSpecial', 'tvEpisode',
                                  'tvSeries', 'tvMiniSeries', 'videoGame'])
def test_non_movies_never_qualify(kind):
    result = probe.classify([dict(key='alpha')], {'alpha': ['a']}, {'a': work('a', kind)})
    assert result['strict_status'] != 'unique_movie'


@pytest.mark.parametrize('other', ['movie', 'tvSeries', 'tvEpisode', 'video', 'tvMovie', 'short'])
def test_ambiguous_movie_never_qualifies(other):
    result = probe.classify([dict(key='alpha')], {'alpha': ['a', 'b']},
                            {'a': work('a'), 'b': work('b', other)})
    assert result['strict_status'] != 'unique_movie'
    assert not result['unique_tconst']


@pytest.mark.parametrize('marker', ['Season 1', 'Episode II', 'Complete Series', 'S01E02'])
def test_series_marker_in_raw_title(marker):
    result = probe.classify([dict(key='alpha', raw_title='Alpha (' + marker + ')')],
                            {'alpha': ['a']}, {'a': work('a')})
    assert result['strict_status'] == 'series_marker'


def test_inconsistent_years_block_even_when_one_source_matches():
    entries = [dict(key='alpha', version=v, years=[y]) for v, y in [('2006', 2001), ('2023', 2002)]]
    result, sources, _ = probe.match_product(entries, {'alpha': ['a']}, {'a': work('a')})
    assert result['strict_status'] == 'year_conflict'
    assert sources['2006']['unique_tconst'] == 'a'
    assert not sources['2023']['unique_tconst']


def test_offline_catalog_and_independent_ids(monkeypatch, tmp_path):
    def record(title):
        return dict(title=title, source='fixture', line_no=1)

    def lookup(*args):
        return {'alpha': ['a'], 'alias': ['a'], 'beta': ['b'], 'ambiguous': ['a', 'b']}, {
            'a': work('a'), 'b': work('b')}

    monkeypatch.setattr(probe, 'imdb_candidates', lookup)
    population = {i: dict(valid_reviews=1, raw_reviews=1) for i in '1234567'}
    first = {i: record('Alpha') for i in '12345'}
    second = {i: record(title) for i, title in zip('1234567', [
        'Alpha', 'Alias', 'Unknown', 'Beta', 'Ambiguous', 'Alpha Bonus', 'Unknown'])}
    rows, _ = probe.match_catalogs(population, set(population), first, second, {})
    probe.write_products(tmp_path, rows)
    saved = load_products(tmp_path / 'new-title-products.csv')
    check, _ = dual_source_consistency(saved)
    assert check['products_both_sources'] == 5
    assert check['same_work'] == 2
    assert check['different_title_but_same_work'] == 1
    assert check['same_work_rate'] == 0.4
    assert saved[2]['unique_tconst_2023'] == ''
    assert saved[4]['unique_tconst_2023'] == ''
    relaxed = saved[5]
    assert relaxed['status'] == 'zero_match'
    assert relaxed['strict_status'] == 'no_strict_movie'
    assert relaxed['relaxed_status'] == 'unique_movie'
    assert not relaxed['imdb_tconst'] and not relaxed['candidate_tconsts']
    summary = dict(per_source={v: dict(hits=dict(products=7), new_products=5, new_valid_reviews=5)
                               for v in ('2006', '2014', '2018', '2023')},
                   joint=dict(hits_union_2006_2023=8, hits_union_all_sources=10,
                              new_products_union=7, new_valid_reviews_union=7,
                              new_products_title_conflict_across_sources=4),
                   imdb_matching=dict(relaxed_recovery={}, series_like_products=0))
    probe.add_matching_summary(summary, rows)
    probe.write_comparison(tmp_path, summary)
    with (tmp_path / 'source-comparison.csv').open(encoding='utf-8-sig') as stream:
        table = list(csv.reader(stream))
    assert all(len(row) == 7 for row in table)
    assert table[1][-2:] == ['8', '10']
    assert table[4][3:6] == ['5', '3', '3']


def test_old_merged_ids_are_not_accepted_as_dual_evidence():
    with pytest.raises(ValueError, match='v2'):
        dual_source_consistency([dict(sources='2006+2023', keys=['alpha'], imdb_tconst='a')])


def test_replay_uses_no_database_or_old_verdict(tmp_path, monkeypatch):
    old = tmp_path / 'old'
    old.mkdir()
    (old / 'new-title-products.csv').write_text(
        'asin,raw_reviews,valid_reviews,status\nx,4,3,zero_match\n', encoding='utf-8')
    previous = dict(
        joint=dict(hits_union_all_sources=9, new_products_union=1, new_valid_reviews_union=3,
                   overlap_2006_2023=1, only_2006=0, only_2023=0),
        per_source={v: dict(hits=dict(products=1), new_products=1, new_valid_reviews=3)
                    for v in ('2006', '2014', '2018', '2023')})
    (old / 'summary.json').write_text(json.dumps(previous), encoding='utf-8')
    monkeypatch.setattr(probe, 'connect', lambda *a, **kw: pytest.fail('unexpected DB access'))
    item = dict(title='Alpha', source='fixture', line_no=1)
    monkeypatch.setattr(probe, 'parse_2006', lambda *a: ({'x': item}, {}, {}))
    monkeypatch.setattr(probe, 'parse_2023', lambda *a: ({}, {'x': [item]}, {}))
    monkeypatch.setattr(probe, 'imdb_candidates', lambda *a: ({'alpha': ['a']}, {'a': work('a')}))
    with pytest.raises(ValueError):
        probe.replay(old, old)
    result = probe.replay(old, tmp_path / 'fresh')
    assert result['dual_source']['same_strict_movie'] == 1
    assert result['imdb_matching']['strict_movie_valid_reviews'] == 3
