"""表级约束测试：在临时 schema 中执行正式 DDL，验证上映证据与口径选择的完整性约束。

需要本地 PostgreSQL 运行时（`python -m etl.local_db`）；数据库不可用时自动跳过，
因此干净检出后仍可离线运行其余上映日期测试。
"""
from uuid import uuid4

import pytest
from psycopg import connect, errors, sql

from etl.local_db import dsn
from etl.release import load as release_load
from etl.release.load import DDL, DIMENSION_SQL

COLUMNS = ('release_event_id, movie_id, imdb_id, wikidata_qid, statement_id, date_precision, '
           'release_decade, release_year, release_month, release_date, date_key, location_entity, '
           'location_label, location_type, country_code, jurisdiction_entity, release_type, '
           'source_name, source_url, source_batch, retrieved_at, confidence, rule_version')
MARKS = ', '.join(['%s'] * 23)
SELECTION_COLUMNS = ('movie_id, rule, release_event_id, selected_value, date_precision, is_primary, '
                     'year_conflict_type, entity_match_status, rule_version')
SELECTION_MARKS = ', '.join(['%s'] * 9)


def event(**overrides):
    row = dict(release_event_id='wd-test-1', movie_id='m1', imdb_id='tt0000001', wikidata_qid='Q1',
               statement_id=None, date_precision='day', release_decade=None, release_year=1980,
               release_month=5, release_date='1980-05-09', date_key=19800509, location_entity=None,
               location_label=None, location_type=None, country_code=None, jurisdiction_entity=None,
               release_type='unknown', source_name='wikidata',
               source_url='https://www.wikidata.org/wiki/Q1', source_batch=1,
               retrieved_at='2026-12-20T00:00:00+00:00', confidence=0.9,
               rule_version='release-normalize-v3')
    row.update(overrides)
    return tuple(row.values())


def selection(**overrides):
    row = dict(movie_id='m1', rule='earliest_known_day', release_event_id='wd-test-1',
               selected_value='1980-05-09', date_precision='day', is_primary=True,
               year_conflict_type='no_conflict', entity_match_status='single_entity',
               rule_version='release-normalize-v3')
    row.update(overrides)
    return tuple(row.values())


@pytest.fixture
def release_schema():
    try:
        conn = connect(dsn('postgres'), autocommit=True, connect_timeout=5)
    except (errors.OperationalError, OSError, KeyError):
        pytest.skip('本地 PostgreSQL 未运行或未初始化；先执行 python -m etl.local_db')
    name = f'wh_release_t_{uuid4().hex[:8]}'
    conn.execute(sql.SQL('CREATE SCHEMA {}').format(sql.Identifier(name)))
    conn.execute(sql.SQL('SET search_path TO {}').format(sql.Identifier(name)))
    try:
        conn.execute('CREATE TABLE movie (movie_id text PRIMARY KEY)')
        conn.execute("INSERT INTO movie VALUES ('m1'), ('m2')")
        conn.execute(DDL.read_text(encoding='utf-8'))
        conn.execute(DIMENSION_SQL, ('1980-01-01', '1980-12-31'))
        yield conn
    finally:
        conn.execute('SET search_path TO public')
        conn.execute(sql.SQL('DROP SCHEMA {} CASCADE').format(sql.Identifier(name)))
        conn.close()


def test_accepts_each_precision(release_schema):
    conn = release_schema
    conn.execute(f'INSERT INTO movie_release_event ({COLUMNS}) VALUES ({MARKS})', event())
    conn.execute(f'INSERT INTO movie_release_event ({COLUMNS}) VALUES ({MARKS})', event(
        release_event_id='wd-test-month', date_precision='month', release_date=None,
        date_key=None, release_month=6))
    conn.execute(f'INSERT INTO movie_release_event ({COLUMNS}) VALUES ({MARKS})', event(
        release_event_id='wd-test-year', date_precision='year', release_date=None,
        date_key=None, release_month=None))
    conn.execute(f'INSERT INTO movie_release_event ({COLUMNS}) VALUES ({MARKS})', event(
        release_event_id='wd-test-decade', date_precision='decade', release_date=None,
        date_key=None, release_year=None, release_month=None, release_decade=1980))
    assert conn.execute('SELECT count(*) FROM movie_release_event').fetchone()[0] == 4


def test_rejects_decade_outside_decade_precision(release_schema):
    with pytest.raises(errors.CheckViolation):
        release_schema.execute(f'INSERT INTO movie_release_event ({COLUMNS}) VALUES ({MARKS})',
                               event(date_precision='year', release_date=None, date_key=None,
                                     release_month=None, release_decade=1980))


def test_rejects_mismatched_date_key(release_schema):
    with pytest.raises(errors.CheckViolation):
        release_schema.execute(f'INSERT INTO movie_release_event ({COLUMNS}) VALUES ({MARKS})',
                               event(date_key=19800510))


def test_rejects_day_precision_without_date(release_schema):
    with pytest.raises(errors.CheckViolation):
        release_schema.execute(f'INSERT INTO movie_release_event ({COLUMNS}) VALUES ({MARKS})',
                               event(release_date=None, date_key=None))


def test_selection_must_reference_same_movie(release_schema):
    conn = release_schema
    conn.execute(f'INSERT INTO movie_release_event ({COLUMNS}) VALUES ({MARKS})', event())
    with pytest.raises(errors.ForeignKeyViolation):
        conn.execute(f'INSERT INTO movie_release_selection ({SELECTION_COLUMNS}) VALUES ({SELECTION_MARKS})',
                     selection(movie_id='m2'))


def test_single_primary_per_movie(release_schema):
    conn = release_schema
    conn.execute(f'INSERT INTO movie_release_event ({COLUMNS}) VALUES ({MARKS})', event())
    conn.execute(f'INSERT INTO movie_release_event ({COLUMNS}) VALUES ({MARKS})',
                 event(release_event_id='wd-test-2', release_date='1980-05-10', date_key=19800510))
    conn.execute(f'INSERT INTO movie_release_selection ({SELECTION_COLUMNS}) VALUES ({SELECTION_MARKS})',
                 selection())
    with pytest.raises(errors.UniqueViolation):
        conn.execute(f'INSERT INTO movie_release_selection ({SELECTION_COLUMNS}) VALUES ({SELECTION_MARKS})',
                     selection(rule='us_release_day', release_event_id='wd-test-2',
                               selected_value='1980-05-10'))


def test_no_event_must_stay_empty(release_schema):
    conn = release_schema
    conn.execute(f'INSERT INTO movie_release_event ({COLUMNS}) VALUES ({MARKS})', event())
    with pytest.raises(errors.CheckViolation):
        conn.execute(f'INSERT INTO movie_release_selection ({SELECTION_COLUMNS}) VALUES ({SELECTION_MARKS})',
                     selection(rule='no_event', selected_value=None, date_precision=None))


def test_duplicate_rule_rejected(release_schema):
    conn = release_schema
    conn.execute(f'INSERT INTO movie_release_event ({COLUMNS}) VALUES ({MARKS})', event())
    conn.execute(f'INSERT INTO movie_release_selection ({SELECTION_COLUMNS}) VALUES ({SELECTION_MARKS})',
                 selection(is_primary=False))
    with pytest.raises(errors.UniqueViolation):
        conn.execute(f'INSERT INTO movie_release_selection ({SELECTION_COLUMNS}) VALUES ({SELECTION_MARKS})',
                     selection(is_primary=False))


def test_v2_baseline_is_optional(monkeypatch):
    """干净数据库没有 v2 快照时，v3 上映扩展仍可独立构建。"""
    try:
        connect(dsn('postgres'), autocommit=True, connect_timeout=5).close()
    except (errors.OperationalError, OSError, KeyError):
        pytest.skip('本地 PostgreSQL 未运行或未初始化')
    monkeypatch.setattr(release_load, 'BASELINE', f'no_such_baseline_{uuid4().hex[:8]}')
    assert release_load.baseline_token('etl') is None
