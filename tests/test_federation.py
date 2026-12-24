from types import SimpleNamespace

import pytest

from warehouse.federation import __main__ as cli
from warehouse.federation import benchmark as federation_benchmark
from warehouse.federation import network, recommend, trend
from warehouse.federation.catalog import parameters
from warehouse.federation.coordinator import Step, execute


def test_shortest_distance_excludes_direct_neighbors():
    edges = {'a': 'abc', 'b': 'abcd', 'c': 'abc'}

    def fetch(query, params):
        if 'ids' not in params:
            return [{'id': 'a'}]
        return [{'id': x} for key in params['ids'] for x in edges[key]]

    assert network.neighbors(SimpleNamespace(fetch=fetch), {'depth': 2}) == ['d']


def test_trend_deduplicates_credits_and_ignores_missing_year():
    credits = [dict(person_id='a', person_name='Actor', movie_id=k) for k in 'xxzy']
    films = [dict(movie_id='x', release_year=2001), dict(movie_id='y', release_year=1999)]
    stats = [dict(movie_id='x', review_count=3, scored_count=2, score_sum=70, positive_count=1)]
    rows = trend.trend(None, {'limit': 1}, credits, films, stats)
    assert [r['release_year'] for r in rows] == [1999, 2001]
    assert rows[0]['avg_score_hundredths'] is None
    assert rows[1]['collaborations'] == 2
    assert rows[1]['avg_score_hundredths'] == 350
    assert rows[1]['positive_pct'] == 50


def test_recommendation_weights_without_reviews():
    films = [dict(movie_id=k, genre='Action', title=k, release_year=2000) for k in 'ab']
    candidates = [dict(movie_id='b', shared=1, total=3, directed=True)]
    rows = recommend.rank(None, {'limit': 1}, films[:1], candidates, films, [])
    assert rows[0]['recommendation'] == .525


@pytest.mark.parametrize('parallel', [False, True])
def test_scheduler_dependency_and_payload(parallel):
    plan = (Step('a', 'postgres', lambda *_: [1]), Step('b', 'spark', lambda *_: [2]),
            Step('c', 'python', lambda db, p, a, b: a + b, ('a', 'b')))
    rows, _, trace = execute(plan, {}, {}, parallel, True)
    assert rows == [1, 2]
    assert trace[0]['parallel_group'] is parallel
    assert trace[0]['payload_bytes'] == 3
    assert trace[-1]['input_rows'] == 2


def test_invalid_range():
    with pytest.raises(ValueError):
        parameters('quality_network', {'start': 2010, 'end': 2000})


def test_empty_results_fail_strict_acceptance(monkeypatch):
    monkeypatch.setattr(cli, 'Benchmark', lambda *_: SimpleNamespace(close=lambda: None))
    monkeypatch.setattr(cli, 'run', lambda *_: dict(complete=True, consistent=True, nonempty=False,
                                                   accepted=False, results=[dict(row_count=0)]))
    monkeypatch.setattr('sys.argv', ['federation', 'fixture', '--case', 'two-hop', '--require-rows'])
    with pytest.raises(SystemExit) as exc:
        cli.main()
    assert exc.value.code == 1


def test_require_rows_accepts_nonempty_results(monkeypatch, capsys):
    monkeypatch.setattr(cli, 'Benchmark', lambda *_: SimpleNamespace(close=lambda: None))
    monkeypatch.setattr(cli, 'run', lambda *_: dict(complete=True, consistent=True, nonempty=True,
                                                   accepted=True, results=[dict(row_count=1)]))
    monkeypatch.setattr('sys.argv', ['federation', 'fixture', '--case', 'two-hop', '--require-rows'])
    cli.main()
    assert '"nonempty": true' in capsys.readouterr().out


@pytest.mark.parametrize('rows, expected', [([], False), ([{'x': 1}], True)])
def test_nonempty_flag_reflects_returned_rows(monkeypatch, rows, expected):
    class FakePostgres:
        def __init__(self, *args, **kwargs):
            self.metadata = {'token': 'test-token'}

        def close(self):
            pass

    def fake_measure(engine, profile, run, repeats):
        return dict(engine=engine, profile=profile, rows=rows, row_count=len(rows),
                    median_ms=1.0, samples_ms=[1.0], stages=[])

    monkeypatch.setattr(federation_benchmark, 'Postgres', FakePostgres)
    monkeypatch.setattr(federation_benchmark, 'ENGINES', ('postgres',))
    monkeypatch.setattr(federation_benchmark, 'PROFILES', ('optimized',))
    monkeypatch.setattr(federation_benchmark, 'measure', fake_measure)
    runner = SimpleNamespace(database='etl', snapshot='bulk_release_v3',
                             verified_backend=lambda *args: object())
    result = federation_benchmark.run(runner, 'popular_cast', {'genre': 'Adventure', 'size': 2}, 1, 'serial')
    assert result['complete'] is True
    assert result['nonempty'] is expected
    assert result['accepted'] is expected


def test_acceptance_status_requires_complete_consistent_and_nonempty():
    assert federation_benchmark.is_accepted(True, True, True, 'compare')
    assert not federation_benchmark.is_accepted(False, None, True, 'compare')
    assert not federation_benchmark.is_accepted(True, None, True, 'compare')
    assert not federation_benchmark.is_accepted(True, False, True, 'compare')
    assert not federation_benchmark.is_accepted(True, True, False, 'compare')
    assert federation_benchmark.is_accepted(True, None, True, 'serial')


def test_dashboard_combines_all_four_views():
    from warehouse.dashboard import ASSETS, STATIC

    for path in ('/', '/federation', '/coverage', '/lineage'):
        html = (STATIC / ASSETS[path][0]).read_text(encoding='utf8')
        for target in ('/', '/federation', '/coverage', '/lineage'):
            assert f'href="{target}"' in html
    assert ASSETS['/federation'] == ASSETS['/']
    assert ASSETS['/favicon.svg'] == ('favicon.svg', 'image/svg+xml')
    assert (STATIC / 'favicon.svg').is_file()
