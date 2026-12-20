"""上映事件规范化：精度留空、去重与稳定标识。"""
from etl.release.normalize import event_id, normalize, value_of


def batch(rows, number=1):
    return [dict(batch=number, retrieved_at='2026-12-20T00:00:00+00:00', rows=rows)]


def row(tconst, date, precision, location=None):
    return dict(tconst=tconst, film='http://www.wikidata.org/entity/Q1', date=date,
                precision=str(precision), country=location)


MOVIES = {'m1': 'tt0000001', 'm2': 'tt0000002', 'm3': 'tt0000003'}


def test_value_never_fills_missing_month_or_day():
    assert value_of('1957-01-01T00:00:00Z', 'year') == '1957'
    assert value_of('1957-05-01T00:00:00Z', 'month') == '1957-05'
    assert value_of('1957-05-04T00:00:00Z', 'day') == '1957-05-04'
    assert value_of('1957-01-01T00:00:00Z', 'decade') == '1950s'


def test_normalize_keeps_precision_gaps():
    events, stats = normalize(batch([
        row('tt0000001', '1957-05-04T00:00:00Z', 11),
        row('tt0000002', '2000-01-01T00:00:00Z', 8),
        row('tt0000003', '1999-07-01T00:00:00Z', 10),
    ]), MOVIES)
    by_movie = {event['movie_id']: event for event in events}
    assert by_movie['m1']['release_date'] == '1957-05-04'
    assert by_movie['m1']['release_month'] == 5
    decade = by_movie['m2']
    assert decade['date_precision'] == 'decade'
    assert decade['release_decade'] == 2000
    assert decade['release_year'] is None and decade['release_month'] is None
    assert decade['release_date'] is None
    assert by_movie['m3']['release_month'] == 7 and by_movie['m3']['release_date'] is None
    assert stats['events'] == 3 and stats['duplicates'] == 0


def test_duplicate_statements_collapse():
    duplicated = row('tt0000001', '1993-02-25T00:00:00Z', 11)
    events, stats = normalize(batch([duplicated, dict(duplicated)]), MOVIES)
    assert len(events) == 1
    assert stats['raw_rows'] == 2 and stats['duplicates'] == 1


def test_event_id_is_stable_and_source_sensitive():
    first = event_id('tt0000001', 'Q1', 'day', '1999-03-31', 'Q30')
    assert first == event_id('tt0000001', 'Q1', 'day', '1999-03-31', 'Q30')
    assert first != event_id('tt0000001', 'Q1', 'day', '1999-03-31', 'Q183')
    assert first != event_id('tt0000001', 'Q2', 'day', '1999-03-31', 'Q30')
    assert first != event_id('tt0000001', 'Q1', 'day', '1999-03-31', 'Q30', 'Q1001')


def test_same_date_from_different_entities_is_kept():
    first = dict(tconst='tt0000001', film='http://www.wikidata.org/entity/Q1',
                 date='1993-02-25T00:00:00Z', precision='11')
    second = dict(first, film='http://www.wikidata.org/entity/Q2')
    events, stats = normalize(batch([first, second]), MOVIES)
    assert len(events) == 2
    assert {event['wikidata_qid'] for event in events} == {'Q1', 'Q2'}
    assert stats['duplicates'] == 0


def test_normalization_is_order_independent():
    first = dict(tconst='tt0000001', film='http://www.wikidata.org/entity/Q1',
                 date='1993-02-25T00:00:00Z', precision='11')
    second = dict(first, film='http://www.wikidata.org/entity/Q2')
    forward, _ = normalize(batch([first, second]), MOVIES)
    backward, _ = normalize(batch([second, first]), MOVIES)
    assert {event['release_event_id'] for event in forward} == {event['release_event_id'] for event in backward}


def test_unknown_movie_is_counted_not_dropped_silently():
    events, stats = normalize(batch([row('tt9999999', '2001-01-01T00:00:00Z', 11)]), MOVIES)
    assert events == []
    assert stats['unknown_movie'] == 1