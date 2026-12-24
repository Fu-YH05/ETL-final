from decimal import Decimal

import pytest
from psycopg import connect
from psycopg.types.json import Jsonb

from etl.local_db import dsn
from etl.product_movie import PRODUCT_MOVIE_UPSERT


def _connection():
    try:
        return connect(dsn('etl'), autocommit=True)
    except Exception:
        pytest.skip('本地 etl 数据库不可用')


def _temp_table(conn):
    conn.execute('''
        CREATE TEMP TABLE product_movie (
            product_id text, movie_id text, relation_type text,
            confidence numeric, evidence jsonb, rule_version text,
            PRIMARY KEY (product_id, movie_id)
        )
    ''')


def _upsert(conn, confidence, evidence, rule):
    conn.execute(PRODUCT_MOVIE_UPSERT, (
        'P1', 'M1', Decimal(confidence), Jsonb(evidence), rule))
    return conn.execute(
        "SELECT confidence::text, evidence, rule_version FROM product_movie WHERE product_id='P1'"
    ).fetchone()


def test_weaker_product_movie_upsert_preserves_stronger_evidence():
    conn = _connection()
    try:
        _temp_table(conn)
        conn.execute('''
            INSERT INTO product_movie
            VALUES ('P1','M1','edition_of',0.97,'{"old":true}'::jsonb,'amazon-catalog-imdb-v1')
        ''')
        result = _upsert(conn, '0.65', {'new': True}, 'movie-merge-v2')
        assert result[0] == '0.97'
        assert result[1]['old'] is True
        assert result[2] == 'amazon-catalog-imdb-v1'
    finally:
        conn.close()


def test_stronger_product_movie_upsert_updates_all_fields():
    conn = _connection()
    try:
        _temp_table(conn)
        conn.execute('''
            INSERT INTO product_movie
            VALUES ('P1','M1','edition_of',0.97,'{"old":true}'::jsonb,'amazon-catalog-imdb-v1')
        ''')
        result = _upsert(conn, '0.98', {'new': True}, 'new-rule')
        assert result[0] == '0.98'
        assert result[1]['new'] is True
        assert result[2] == 'new-rule'
    finally:
        conn.close()


def test_equal_product_movie_upsert_keeps_existing_evidence():
    conn = _connection()
    try:
        _temp_table(conn)
        conn.execute('''
            INSERT INTO product_movie
            VALUES ('P1','M1','edition_of',0.97,'{"old":true}'::jsonb,'old-rule')
        ''')
        result = _upsert(conn, '0.97', {'new': True}, 'new-rule')
        assert result[0] == '0.97'
        assert result[1]['old'] is True
        assert result[2] == 'old-rule'
    finally:
        conn.close()
