import csv

import pytest

from experiments import external_catalog_validation as audit


@pytest.mark.parametrize('dual,mentions,label', [
    (True, 1, 'A+'), (True, 0, 'A'), (False, 2, 'A'), (False, 0, 'B')])
def test_evidence_tier(dual, mentions, label):
    row = dict(strict_status='unique_movie', unique_tconst_2006='tt1' if dual else '',
               unique_tconst_2023='tt1')
    assert audit.tier(row, mentions) == label


def test_tv_and_conflicts_never_promoted_by_mentions():
    row = dict(strict_status='series_marker', status='unique_tv', imdb_kind='tvSeries',
               candidate_tconsts=['tt1'], catalog_year_conflict='False')
    assert audit.tier(row, 20) == 'TV'
    row['candidate_tconsts'].append('tt2')
    assert audit.tier(row, 20) == 'C'
    row['status'] = 'movie_series_conflict'
    assert audit.tier(row, 20) == 'C'


def test_backtest_abstentions_and_tv_errors():
    row = dict(strict_status='unique_movie', imdb_tconst='tt1')
    assert audit.outcome('movie', audit.movie_id('tt1'), row) == 'same_id'
    assert audit.outcome('movie', audit.movie_id('tt2'), row) == 'different_id'
    assert audit.outcome('series', None, row) == 'tv_as_movie'
    assert audit.outcome('movie', None, {}) == 'no_title'
    assert audit.outcome('series', None, dict(strict_status='ambiguous')) == 'abstained'


def test_identity_keeps_anonymous_reviews_separate():
    fields = {b'review/userId': b'user', b'review/time': b'99999999',
              b'review/score': b'4.0', b'review/text': b'  Sample '}
    original = audit.identity(fields, 1)[0]
    fields[b'review/text'] = b'sample'
    fields[b'review/score'] = b'4'
    assert audit.identity(fields, 2)[0] == original
    fields[b'review/score'] = b'3'
    assert audit.identity(fields, 2)[0] != original
    fields[b'review/userId'] = b''
    assert audit.identity(fields, 1)[0] != audit.identity(fields, 2)[0]


def test_reference_labels_hidden(monkeypatch, tmp_path):
    monkeypatch.setattr(audit, 'OUT', tmp_path)
    monkeypatch.setattr(audit, 'reference', lambda: {'a': ('movie', 'hidden'), 'b': ('series', None)})
    monkeypatch.setattr(audit, 'parse_2006', lambda *args: ({}, {}, {}))
    monkeypatch.setattr(audit, 'parse_2023', lambda *args: ({}, {}, {}))
    monkeypatch.setattr(audit, 'evaluate', lambda: None)

    def matcher(population, wanted, *sources):
        assert wanted == {'a', 'b'}
        assert all(row == dict(raw_reviews=0, valid_reviews=0) for row in population.values())
        return [dict(asin='a', valid_reviews=0)], 0

    monkeypatch.setattr(audit, 'match_catalogs', matcher)
    audit.backtest()
    with (tmp_path / 'new-title-products.csv').open(encoding='utf-8-sig') as fp:
        assert next(csv.DictReader(fp))['asin'] == 'a'
