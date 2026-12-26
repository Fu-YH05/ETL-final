import csv
import json

import pytest

from experiments import external_catalog_coverage as probe
from experiments.external_catalog_selfcheck import dual_source_consistency, load_products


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
