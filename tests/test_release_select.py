"""默认上映口径选择：同一电影同一口径只能有一个选中事件。"""
from etl.release.select import select

MOVIES = {'m1': 'tt0000001', 'm2': 'tt0000002', 'm3': 'tt0000003', 'm4': 'tt0000004'}


def event(tconst, event_id, precision, value, location=None, year=None, month=None, decade=None):
    return dict(release_event_id=event_id, tconst=tconst, movie_id='', date_precision=precision,
                release_date=value if precision == 'day' else None,
                release_year=year, release_month=month, release_decade=decade,
                location_entity=location, wikidata_qid='Q1')


def test_us_day_wins_and_earliest_is_kept_separately():
    events = [
        event('tt0000001', 'e1', 'day', '1999-03-31', 'Q183', year=1999, month=3),
        event('tt0000001', 'e2', 'day', '1999-06-17', 'Q30', year=1999, month=6),
    ]
    rows = select(events, MOVIES, imdb_years={'m1': 1999})
    chosen = {row['rule']: row for row in rows if row['movie_id'] == 'm1'}
    assert chosen['us_release_day']['is_primary'] and chosen['us_release_day']['value'] == '1999-06-17'
    assert chosen['earliest_known_day']['value'] == '1999-03-31'
    assert not chosen['earliest_known_day']['is_primary']


def test_precision_fallback_order():
    events = [
        event('tt0000002', 'e3', 'year', None, year=1975),
        event('tt0000003', 'e4', 'decade', '2000s', decade=2000),
    ]
    rows = {row['movie_id']: row for row in select(events, MOVIES)}
    assert rows['m2']['rule'] == 'year_only' and rows['m2']['value'] == '1975'
    assert rows['m3']['rule'] == 'decade_only' and rows['m3']['value'] == '2000s'
    assert rows['m3']['is_primary'] and rows['m3']['date_precision'] == 'decade'


def test_no_event_movie_has_no_primary_event():
    rows = [row for row in select([], MOVIES) if row['movie_id'] == 'm4']
    assert len(rows) == 1
    assert rows[0]['rule'] == 'no_event' and rows[0]['release_event_id'] is None
    assert not rows[0]['is_primary']


def test_one_primary_per_movie():
    events = [
        event('tt0000001', 'e1', 'day', '1999-03-31', 'Q183', year=1999, month=3),
        event('tt0000001', 'e2', 'day', '1999-06-17', 'Q30', year=1999, month=6),
        event('tt0000001', 'e3', 'year', None, year=1998),
    ]
    rows = select(events, MOVIES, imdb_years={'m1': 1999})
    primaries = [row for row in rows if row['is_primary']]
    assert len(primaries) == len({row['movie_id'] for row in primaries})
    assert primaries[0]['rule'] == 'us_release_day'


def test_conflict_types_split_default_and_all_events():
    same_year = [event('tt0000001', 'e1', 'day', '1975-06-01', 'Q30', year=1975, month=6),
                 event('tt0000001', 'e2', 'year', None, year=1974)]
    rows = [row for row in select(same_year, MOVIES, imdb_years={'m1': 1974}) if row['movie_id'] == 'm1']
    assert {row['conflict_type'] for row in rows} == {'selection_year_mismatch'}
    different = [event('tt0000001', 'e1', 'day', '1975-06-01', 'Q30', year=1975, month=6)]
    rows = [row for row in select(different, MOVIES, imdb_years={'m1': 1974}) if row['movie_id'] == 'm1']
    assert {row['conflict_type'] for row in rows} == {'all_event_year_mismatch'}
    rows = [row for row in select(different, MOVIES, imdb_years={'m1': 1974}, ambiguous={'m1'})
            if row['movie_id'] == 'm1']
    assert {row['conflict_type'] for row in rows} == {'all_event_year_mismatch'}
    assert {row['entity_match_status'] for row in rows} == {'multi_entity'}