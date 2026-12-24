from decimal import Decimal

import pytest
from psycopg import connect
from psycopg.types.json import Jsonb

from etl.local_db import dsn
from etl.match_imdb_candidates import CANDIDATE_UPSERT


def _connection():
    try:
        return connect(dsn('etl'), autocommit=True)
    except Exception:
        pytest.skip('本地 etl 数据库不可用')


def _temp_table(conn):
    conn.execute('''
        CREATE TEMP TABLE external_work_candidate (
            product_id text, external_source text, external_id text,
            source_record_id text, work_type text, primary_title text,
            original_title text, start_year integer, genres text[],
            score numeric, decision_status text, evidence jsonb, rule_version text,
            PRIMARY KEY (product_id, external_source, external_id)
        )
    ''')


def _upsert(conn, asin, source_id, score, status, evidence, rule):
    return conn.execute(CANDIDATE_UPSERT, (
        asin, 'tt1', source_id, 'movie', 'Title', 'Original', 2000,
        ['Drama'], Decimal(score), status, Jsonb(evidence), rule)).fetchone()


def test_lower_new_score_does_not_replace_auto_link_evidence():
    conn = _connection()
    try:
        _temp_table(conn)
        conn.execute('''
            INSERT INTO external_work_candidate
            VALUES ('P1','imdb','tt1','old-source','movie','Title','Original',2000,
                    ARRAY['Drama'],1.0,'auto_link','{"old":true}'::jsonb,'old-rule')
        ''')
        result = _upsert(conn, 'P1', 'new-source', '0.65', 'candidate', {'new': True}, 'new-rule')
        assert result[0] == 'auto_link'
        assert result[1] == Decimal('1.0')
        assert result[2]['old'] is True
        assert result[3] == 'old-rule'
        source = conn.execute(
            "SELECT source_record_id FROM external_work_candidate WHERE product_id='P1'").fetchone()[0]
        assert source == 'old-source'
    finally:
        conn.close()


def test_equal_score_keeps_auto_link_status_and_its_evidence_together():
    conn = _connection()
    try:
        _temp_table(conn)
        conn.execute('''
            INSERT INTO external_work_candidate
            VALUES ('P2','imdb','tt1','old-source','movie','Title','Original',2000,
                    ARRAY['Drama'],1.0,'auto_link','{"old":true}'::jsonb,'old-rule')
        ''')
        result = _upsert(conn, 'P2', 'new-source', '1.0', 'candidate', {'new': True}, 'new-rule')
        assert result[0] == 'auto_link'
        assert result[2]['old'] is True
        assert result[3] == 'old-rule'
        source = conn.execute(
            "SELECT source_record_id FROM external_work_candidate WHERE product_id='P2'").fetchone()[0]
        assert source == 'old-source'
    finally:
        conn.close()


def test_higher_new_score_uses_new_evidence_and_rule():
    conn = _connection()
    try:
        _temp_table(conn)
        conn.execute('''
            INSERT INTO external_work_candidate
            VALUES ('P3','imdb','tt1','old-source','movie','Title','Original',2000,
                    ARRAY['Drama'],0.65,'candidate','{"old":true}'::jsonb,'old-rule')
        ''')
        result = _upsert(conn, 'P3', 'new-source', '1.0', 'auto_link', {'new': True}, 'new-rule')
        assert result[0] == 'auto_link'
        assert result[1] == Decimal('1.0')
        assert result[2]['new'] is True
        assert result[3] == 'new-rule'
        source = conn.execute(
            "SELECT source_record_id FROM external_work_candidate WHERE product_id='P3'").fetchone()[0]
        assert source == 'new-source'
    finally:
        conn.close()


def test_higher_new_score_updates_candidate_metadata():
    conn = _connection()
    try:
        _temp_table(conn)
        conn.execute('''
            INSERT INTO external_work_candidate
            VALUES ('P4','imdb','tt1','old-source','movie','Old Title','Old Original',1990,
                    ARRAY['Drama'],0.65,'candidate','{"old":true}'::jsonb,'old-rule')
        ''')
        conn.execute(CANDIDATE_UPSERT, (
            'P4', 'tt1', 'new-source', 'short', 'New Title', 'New Original', 2001,
            ['Comedy'], Decimal('1.0'), 'auto_link', Jsonb({'new': True}), 'new-rule'))
        row = conn.execute('''
            SELECT work_type, primary_title, original_title, start_year, genres,
                   score::text, decision_status, rule_version
            FROM external_work_candidate WHERE product_id='P4'
        ''').fetchone()
        assert row == ('short', 'New Title', 'New Original', 2001, ['Comedy'],
                       '1.0', 'auto_link', 'new-rule')
    finally:
        conn.close()
